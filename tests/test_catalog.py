from __future__ import annotations

import copy
import errno
import gzip
import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pytest
import requests

from costco_tracker.catalog import (
    CATALOG_ENDPOINT,
    TAIPEI_TZ,
    CatalogCrawler,
    _compute_complete,
    convert_utc_to_taipei_iso,
    extract_category_path,
    parse_catalog_product,
    parse_image_url,
    parse_product_url,
    validate_catalog_url,
)
from costco_tracker.cli import _cmd_crawl_all, build_parser, main

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "catalog_probe_sample.json"


def _load_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_data: Any = None,
        json_error: Exception | None = None,
        headers: dict[str, str] | None = None,
        url: str = CATALOG_ENDPOINT,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error
        self.headers = headers or {}
        self.url = url
        self.is_redirect = 300 <= status_code < 400 and "Location" in self.headers
        self.is_permanent_redirect = status_code in (301, 308) and "Location" in self.headers

    def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._json_data


class FakeSession:
    def __init__(
        self,
        handler: Callable[[str, dict[str, Any], float | None, bool], Any],
        clock: FakeClock,
        request_duration: float = 0.0,
    ) -> None:
        self.handler = handler
        self.clock = clock
        self.request_duration = request_duration
        self.calls: list[dict[str, Any]] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        allow_redirects: bool = True,
    ) -> Any:
        start_time = self.clock()
        self.calls.append(
            {
                "url": url,
                "params": dict(params or {}),
                "timeout": timeout,
                "allow_redirects": allow_redirects,
                "started_at": start_time,
            }
        )
        if self.request_duration:
            self.clock.now += self.request_duration
        result = self.handler(url, dict(params or {}), timeout, allow_redirects)
        if isinstance(result, BaseException):
            raise result
        return result


def _read_jsonl_gz(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, mode="rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _fixed_taipei_now(
    year: int = 2026,
    month: int = 12,
    day: int = 11,
    hour: int = 20,
    minute: int = 30,
    second: int = 0,
) -> Callable[[], datetime]:
    base = datetime(year, month, day, hour, minute, second, tzinfo=TAIPEI_TZ)
    calls = {"n": 0}

    def _now() -> datetime:
        val = base + timedelta(seconds=calls["n"] * 5)
        calls["n"] += 1
        return val

    return _now


def _make_product(code: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "code": code,
        "name": f"測試商品 {code}",
        "englishName": f"Test Product {code}",
        "url": f"/Food-Dining/Snacks/Nuts-Jerky/Test-Product-{code}/p/{code}",
        "images": [
            {
                "format": "product",
                "imageType": "PRIMARY",
                "url": f"/medias/sys_master/images/{code}.jpg",
            }
        ],
        "price": {"value": 100.0, "currencyIso": "TWD"},
        "basePrice": {"value": 120.0, "currencyIso": "TWD"},
        "couponDiscount": {
            "discountValue": 20.0,
            "discountStartDate": "2026-11-29T16:00:00.000Z",
            "discountEndDate": "2026-12-20T15:59:59.999Z",
        },
        "stock": {"stockLevelStatus": "inStock"},
        "averageRating": 4.7,
        "numberOfReviews": 12,
        "pricePerUnit": {"value": 10.0, "currencyIso": "TWD"},
        "unitType": "包",
        "warehousePickupOnly": False,
        "warehouseFulfilled": False,
        "availableForPickup": False,
        "purchasable": True,
        "hidePriceValue": False,
        "isBaseProduct": False,
        "maxOrderQuantity": 5,
    }
    base.update(overrides)
    return base


def test_fixture_is_small_and_parses_all_real_products() -> None:
    assert FIXTURE_PATH.exists()
    assert FIXTURE_PATH.stat().st_size < 100 * 1024

    fixture = _load_fixture()
    products = fixture["products"]
    assert len(products) == 6

    parsed = {rec["code"]: rec for p in products if (rec := parse_catalog_product(p))}
    assert set(parsed.keys()) == {"163007", "164155", "229227", "994805", "161741", "126402-B"}

    # No promo, no reviews, no unit price, in stock
    shaver = parsed["163007"]
    assert shaver["name"] == "徠芬 往復式電動刮鬍刀 P3"
    assert shaver["english_name"] == "Laifen Electric Shaver P3"
    assert shaver["url"] == (
        "https://www.costco.com.tw/Televisions-Appliances/Small-Appliances/"
        "Hair-Skin-Care-Tools/Laifen-Electric-Shaver-P3/p/163007"
    )
    assert shaver["category_path"] == [
        "Televisions-Appliances",
        "Small-Appliances",
        "Hair-Skin-Care-Tools",
    ]
    assert shaver["image_url"] == "https://www.costco.com.tw/medias/sys_master/images/h4b/hf4/491324461449246.jpg"
    assert shaver["price"] == 2999.0
    assert shaver["base_price"] == 2999.0
    assert shaver["currency"] == "TWD"
    assert shaver["discount_amount"] is None
    assert shaver["promo_start"] is None
    assert shaver["promo_end"] is None
    assert shaver["stock_status"] == "inStock"
    assert shaver["average_rating"] is None
    assert shaver["review_count"] is None
    assert shaver["price_per_unit"] is None
    assert shaver["unit_type"] is None
    assert shaver["purchasable"] is True
    assert shaver["is_base_product"] is False
    assert shaver["max_order_quantity"] == 500

    # Out of stock product
    kettle = parsed["164155"]
    assert kettle["stock_status"] == "outOfStock"
    assert kettle["average_rating"] is None
    assert kettle["review_count"] is None

    # Promotion with dates, reviews, unit price
    trail_mix = parsed["229227"]
    assert trail_mix["price"] == 469.0
    assert trail_mix["base_price"] == 579.0
    assert trail_mix["discount_amount"] == 110.0
    assert trail_mix["promo_start"] == "2026-11-30T00:00:00+08:00"
    assert trail_mix["promo_end"] == "2026-12-20T23:59:59+08:00"
    assert trail_mix["average_rating"] == 4.9
    assert trail_mix["review_count"] == 69
    assert trail_mix["price_per_unit"] == 23.45
    assert trail_mix["unit_type"] == "包"

    # /c/ fallback URL yields empty category_path
    weider = parsed["994805"]
    assert weider["category_path"] == []

    # 4-level category path
    tv = parsed["161741"]
    assert tv["category_path"] == [
        "Televisions-Appliances",
        "TV-Home-Entertainment",
        "Televisions-TV-Accessories",
        "50-59-TVs",
    ]

    # Discount without promo dates, base product, purchasable=False
    duvet = parsed["126402-B"]
    assert duvet["discount_amount"] == 600.0
    assert duvet["promo_start"] is None
    assert duvet["promo_end"] is None
    assert duvet["purchasable"] is False
    assert duvet["is_base_product"] is True


def test_paging_to_end_and_refreshing_pagination_mid_run(tmp_path: Path) -> None:
    fixture = _load_fixture()
    prods = fixture["products"]
    # Simulate totalPages growing from 2 -> 3 mid-run, 2 products per page
    pages = {
        0: {
            "pagination": {"currentPage": 0, "pageSize": 2, "totalPages": 2, "totalResults": 4},
            "products": prods[0:2],
        },
        1: {
            "pagination": {"currentPage": 1, "pageSize": 2, "totalPages": 3, "totalResults": 6},
            "products": prods[2:4],
        },
        2: {
            "pagination": {"currentPage": 2, "pageSize": 2, "totalPages": 3, "totalResults": 6},
            "products": prods[4:6],
        },
    }

    clock = FakeClock()

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        assert allow_redirects is False
        assert params["query"] == ":price-asc"
        assert params["fields"] == "FULL"
        assert params["lang"] == "zh_TW"
        assert params["curr"] == "TWD"
        return FakeResponse(json_data=pages[params["currentPage"]])

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path, sort="price-asc")

    assert result.complete is True
    assert result.stop_reason == "completed"
    assert result.request_count == 3
    assert result.pages_expected == 3
    assert result.pages_fetched == 3
    assert result.pages_failed == []
    assert result.total_results == 6
    assert result.unique_products == 6
    assert result.duplicates == 0
    assert result.skipped == 0
    assert result.run_id == "20261211T203000"
    assert result.started_at == "2026-12-11T20:30:00+08:00"
    assert result.finished_at.endswith("+08:00")

    # Verify gzipped JSONL has readable Chinese (ensure_ascii=False)
    raw_text = gzip.open(result.snapshot_path, mode="rt", encoding="utf-8").read()
    assert "徠芬 往復式電動刮鬍刀 P3" in raw_text
    assert "\\u" not in raw_text

    records = _read_jsonl_gz(result.snapshot_path)
    assert len(records) == 6
    meta = json.loads(result.metadata_path.read_text(encoding="utf-8"))
    assert meta["complete"] is True
    assert meta["unique_products"] == 6
    assert meta["pages_expected"] == 3


def test_minimum_spacing_enforced_across_pages_and_retries(tmp_path: Path) -> None:
    clock = FakeClock(start=0.0)
    attempts = {"p0": 0}

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        page = params["currentPage"]
        if page == 0:
            attempts["p0"] += 1
            if attempts["p0"] == 1:
                return FakeResponse(status_code=503)
            if attempts["p0"] == 2:
                return requests.Timeout("timed out")
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 2, "totalResults": 2},
                    "products": [_make_product("A1")],
                }
            )
        return FakeResponse(
            json_data={
                "pagination": {"totalPages": 2, "totalResults": 2},
                "products": [_make_product("A2")],
            }
        )

    # Simulate each request taking 0.3s
    session = FakeSession(handler, clock, request_duration=0.3)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path, delay_seconds=2.0)

    assert result.complete is True
    assert result.request_count == 4
    starts = [c["started_at"] for c in session.calls]
    gaps = [starts[i] - starts[i - 1] for i in range(1, len(starts))]
    assert all(gap >= 2.0 - 1e-9 for gap in gaps)
    # Growing back-off on retries: gap after 2nd failure > gap after 1st failure
    assert gaps[1] > gaps[0]


def test_max_requests_hard_cap_includes_retries(tmp_path: Path) -> None:
    clock = FakeClock()
    call_no = {"n": 0}

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        call_no["n"] += 1
        page = params["currentPage"]
        if page == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 5, "totalResults": 5},
                    "products": [_make_product("P0")],
                }
            )
        # Page 1 keeps returning 500 -> consumes remaining request budget
        return FakeResponse(status_code=500)

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path, max_requests=3)

    assert result.request_count == 3
    assert len(session.calls) == 3
    assert result.stop_reason == "max_requests_reached"
    assert result.complete is False
    assert result.pages_fetched == 1
    assert len(result.pages_failed) == 1
    assert result.pages_failed[0]["page"] == 1


def test_403_stops_run_immediately_without_retry(tmp_path: Path) -> None:
    clock = FakeClock()

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        if params["currentPage"] == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 3, "totalResults": 3},
                    "products": [_make_product("P0")],
                }
            )
        return FakeResponse(status_code=403)

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.request_count == 2
    assert result.stop_reason == "http_403"
    assert result.complete is False
    assert result.pages_fetched == 1
    assert result.pages_failed == [{"page": 1, "error": "HTTP 403 Forbidden"}]


def test_429_honours_retry_after_up_to_60s_and_respects_min_delay(tmp_path: Path) -> None:
    clock = FakeClock(start=0.0)
    hits = {"n": 0}

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        hits["n"] += 1
        if hits["n"] == 1:
            return FakeResponse(status_code=429, headers={"Retry-After": "12"})
        if hits["n"] == 2:
            # Retry-After smaller than min delay (1.5) must still wait at least 1.5s
            return FakeResponse(status_code=429, headers={"Retry-After": "0.5"})
        return FakeResponse(
            json_data={
                "pagination": {"totalPages": 1, "totalResults": 1},
                "products": [_make_product("OK1")],
            }
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.complete is True
    assert result.request_count == 3
    starts = [c["started_at"] for c in session.calls]
    assert starts[1] - starts[0] == pytest.approx(12.0)
    assert starts[2] - starts[1] == pytest.approx(1.5)


def test_429_with_retry_after_over_60s_ends_run_without_sleeping(tmp_path: Path) -> None:
    clock = FakeClock(start=0.0)

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        return FakeResponse(status_code=429, headers={"Retry-After": "120"})

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.request_count == 1
    assert clock.sleeps == []
    assert result.stop_reason == "retry_after_exceeded"
    assert result.complete is False
    assert len(result.pages_failed) == 1
    assert "120" in result.pages_failed[0]["error"]


def test_429_with_http_date_retry_after(tmp_path: Path) -> None:
    clock = FakeClock(start=0.0)
    fixed_dt = datetime(2026, 12, 11, 20, 30, 0, tzinfo=TAIPEI_TZ)
    # 10 seconds later in UTC (12:30:10 GMT)
    retry_http_date = "Fri, 11 Dec 2026 12:30:10 GMT"
    hits = {"n": 0}

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        hits["n"] += 1
        if hits["n"] == 1:
            return FakeResponse(status_code=429, headers={"Retry-After": retry_http_date})
        return FakeResponse(
            json_data={
                "pagination": {"totalPages": 1, "totalResults": 1},
                "products": [_make_product("OK1")],
            }
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=lambda: fixed_dt)
    result = crawler.crawl(tmp_path)

    assert result.complete is True
    assert session.calls[1]["started_at"] - session.calls[0]["started_at"] == pytest.approx(10.0)


def test_failed_page_records_error_and_continues_to_next_page(tmp_path: Path) -> None:
    clock = FakeClock()

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        page = params["currentPage"]
        if page == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 3, "totalResults": 3},
                    "products": [_make_product("P0")],
                }
            )
        if page == 1:
            return FakeResponse(json_error=json.JSONDecodeError("bad json", "{", 1))
        return FakeResponse(
            json_data={
                "pagination": {"totalPages": 3, "totalResults": 3},
                "products": [_make_product("P2")],
            }
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.pages_expected == 3
    assert result.pages_fetched == 2
    assert len(result.pages_failed) == 1
    assert result.pages_failed[0]["page"] == 1
    assert "invalid JSON" in result.pages_failed[0]["error"]
    assert result.unique_products == 2
    assert result.complete is False


def test_five_consecutive_failures_end_run(tmp_path: Path) -> None:
    clock = FakeClock()

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        page = params["currentPage"]
        if page == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 10, "totalResults": 10},
                    "products": [_make_product("P0")],
                }
            )
        if page == 1:
            return FakeResponse(status_code=404)
        if page == 2:
            # Succeeds -> resets consecutive failure counter!
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 10, "totalResults": 10},
                    "products": [_make_product("P2")],
                }
            )
        # Pages 3, 4, 5, 6, 7 all fail -> 5 in a row stops the run before page 8
        return FakeResponse(status_code=400)

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.stop_reason == "consecutive_failures"
    assert result.complete is False
    assert result.pages_fetched == 2
    assert [f["page"] for f in result.pages_failed] == [1, 3, 4, 5, 6, 7]
    requested_pages = [c["params"]["currentPage"] for c in session.calls]
    assert 8 not in requested_pages


def test_redirect_refused_and_counted_as_page_failure(tmp_path: Path) -> None:
    clock = FakeClock()

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        assert allow_redirects is False
        page = params["currentPage"]
        if page == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 2, "totalResults": 2},
                    "products": [_make_product("P0")],
                }
            )
        return FakeResponse(
            status_code=302,
            headers={"Location": "https://evil.example.com/login"},
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.request_count == 2  # Redirect is NOT retried
    assert result.pages_fetched == 1
    assert len(result.pages_failed) == 1
    assert result.pages_failed[0]["page"] == 1
    assert "redirect refused" in result.pages_failed[0]["error"]
    assert result.complete is False


def test_duplicates_kept_once_and_counted(tmp_path: Path) -> None:
    clock = FakeClock()
    pages = {
        0: {
            "pagination": {"totalPages": 2, "totalResults": 3},
            "products": [_make_product("DUP1", name="第一個版本"), _make_product("UNIQ1")],
        },
        1: {
            "pagination": {"totalPages": 2, "totalResults": 3},
            "products": [_make_product("DUP1", name="第二個版本"), _make_product("UNIQ2")],
        },
    }

    session = FakeSession(lambda u, p, t, r: FakeResponse(json_data=pages[p["currentPage"]]), clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.unique_products == 3
    assert result.duplicates == 1
    assert result.complete is True
    records = _read_jsonl_gz(result.snapshot_path)
    assert [r["code"] for r in records] == ["DUP1", "UNIQ1", "UNIQ2"]
    assert records[0]["name"] == "第一個版本"


def test_missing_code_skipped_and_each_missing_field_becomes_null() -> None:
    # Missing or malformed code -> skipped (returns None)
    for bad in [None, "not-a-dict", {}, {"code": ""}, {"code": "   "}, {"code": None}, {"code": True}, {"code": []}]:
        assert parse_catalog_product(bad) is None

    # Minimal valid product with ONLY code -> every other field is null (category_path=[])
    minimal = parse_catalog_product({"code": "ONLY-CODE"})
    assert minimal is not None
    expected_keys = {
        "code",
        "name",
        "english_name",
        "url",
        "category_path",
        "image_url",
        "price",
        "base_price",
        "currency",
        "discount_amount",
        "promo_start",
        "promo_end",
        "stock_status",
        "average_rating",
        "review_count",
        "price_per_unit",
        "unit_type",
        "warehouse_pickup_only",
        "warehouse_fulfilled",
        "available_for_pickup",
        "purchasable",
        "hide_price",
        "is_base_product",
        "max_order_quantity",
    }
    assert set(minimal.keys()) == expected_keys
    assert minimal["code"] == "ONLY-CODE"
    assert minimal["category_path"] == []
    for k in expected_keys - {"code", "category_path"}:
        assert minimal[k] is None, f"expected {k} to be None when missing"

    # Drop each single API field one by one from a full product and verify corresponding output field is None / []
    full = _make_product("FULL1")
    field_map = [
        ("name", "name", None),
        ("englishName", "english_name", None),
        ("url", "url", None),
        ("url", "category_path", []),
        ("images", "image_url", None),
        ("price", "price", None),
        ("basePrice", "base_price", None),
        ("stock", "stock_status", None),
        ("averageRating", "average_rating", None),
        ("numberOfReviews", "review_count", None),
        ("pricePerUnit", "price_per_unit", None),
        ("unitType", "unit_type", None),
        ("warehousePickupOnly", "warehouse_pickup_only", None),
        ("warehouseFulfilled", "warehouse_fulfilled", None),
        ("availableForPickup", "available_for_pickup", None),
        ("purchasable", "purchasable", None),
        ("hidePriceValue", "hide_price", None),
        ("isBaseProduct", "is_base_product", None),
        ("maxOrderQuantity", "max_order_quantity", None),
    ]
    for api_key, out_key, expected in field_map:
        variant = copy.deepcopy(full)
        variant.pop(api_key, None)
        rec = parse_catalog_product(variant)
        assert rec is not None
        assert rec[out_key] == expected, f"dropping {api_key} should make {out_key} == {expected!r}"

    # Drop couponDiscount (and ensure no discountPrice) -> discount & promo dates become None
    no_promo = copy.deepcopy(full)
    no_promo.pop("couponDiscount")
    rec_no_promo = parse_catalog_product(no_promo)
    assert rec_no_promo is not None
    assert rec_no_promo["discount_amount"] is None
    assert rec_no_promo["promo_start"] is None
    assert rec_no_promo["promo_end"] is None

    # Drop currencyIso from both price and basePrice -> currency is None (never guessed!)
    no_curr = copy.deepcopy(full)
    no_curr["price"].pop("currencyIso")
    no_curr["basePrice"].pop("currencyIso")
    assert parse_catalog_product(no_curr)["currency"] is None


def test_malformed_values_and_zero_reviews_never_crash() -> None:
    malformed = {
        "code": "BAD1",
        "name": 12345,
        "englishName": ["not", "str"],
        "url": "https://evil.example.com/Food/Item/p/BAD1",
        "images": [{"format": "product", "imageType": "PRIMARY", "url": "http://insecure.example.com/a.jpg"}],
        "price": {"value": "NaN", "currencyIso": 999},
        "basePrice": "not-a-dict",
        "couponDiscount": {
            "discountValue": True,
            "discountStartDate": "not-a-date",
            "discountEndDate": "2026-12-20T15:59:59",  # naive -> null
        },
        "stock": "inStock",
        "averageRating": 4.5,
        "numberOfReviews": 0,  # 0 reviews -> average_rating must be null!
        "pricePerUnit": {"value": float("inf")},
        "unitType": "",
        "warehousePickupOnly": "false",
        "warehouseFulfilled": 0,
        "availableForPickup": 1,
        "purchasable": "true",
        "hidePriceValue": None,
        "isBaseProduct": [],
        "maxOrderQuantity": True,  # bool is subclass of int -> must be rejected
    }
    rec = parse_catalog_product(malformed)
    assert rec is not None
    assert rec["code"] == "BAD1"
    assert rec["name"] is None
    assert rec["english_name"] is None
    assert rec["url"] is None
    assert rec["category_path"] == []
    assert rec["image_url"] is None
    assert rec["price"] is None
    assert rec["base_price"] is None
    assert rec["currency"] is None
    assert rec["discount_amount"] is None
    assert rec["promo_start"] is None
    assert rec["promo_end"] is None
    assert rec["stock_status"] is None
    assert rec["review_count"] == 0
    assert rec["average_rating"] is None
    assert rec["price_per_unit"] is None
    assert rec["unit_type"] is None
    assert rec["warehouse_pickup_only"] is None
    assert rec["warehouse_fulfilled"] is None
    assert rec["available_for_pickup"] is None
    assert rec["purchasable"] is None
    assert rec["hide_price"] is None
    assert rec["is_base_product"] is None
    assert rec["max_order_quantity"] is None


def test_date_conversion_and_url_helpers() -> None:
    assert convert_utc_to_taipei_iso("2026-12-20T15:59:59.999Z") == "2026-12-20T23:59:59+08:00"
    assert convert_utc_to_taipei_iso("2026-11-29T16:00:00.000Z") == "2026-11-30T00:00:00+08:00"
    assert convert_utc_to_taipei_iso("2026-12-20T15:59:59+00:00") == "2026-12-20T23:59:59+08:00"
    assert convert_utc_to_taipei_iso("2026-12-20T23:59:59") is None
    assert convert_utc_to_taipei_iso("garbage") is None
    assert convert_utc_to_taipei_iso(None) is None

    assert parse_product_url("/Food/Snacks/Item/p/123") == "https://www.costco.com.tw/Food/Snacks/Item/p/123"
    assert parse_product_url("https://www.costco.com.tw/Food/Item/p/123") == "https://www.costco.com.tw/Food/Item/p/123"
    assert parse_product_url("https://www.costco.com/Item/p/123") is None
    assert parse_product_url("https://evil.costco.com.tw.attacker.com/p/123") is None
    assert parse_product_url("http://www.costco.com.tw/p/123") is None
    assert parse_product_url("javascript:alert(1)") is None

    assert extract_category_path("https://www.costco.com.tw/A/B/C/Slug/p/123") == ["A", "B", "C"]
    assert extract_category_path("https://www.costco.com.tw/c/Slug/p/123") == []
    assert extract_category_path("https://www.costco.com.tw/p/123") == []

    with pytest.raises(ValueError):
        validate_catalog_url("http://www.costco.com.tw/rest/v2/taiwan/products/search")
    with pytest.raises(ValueError):
        validate_catalog_url("https://costco.com.tw/rest/v2/taiwan/products/search")
    with pytest.raises(ValueError):
        validate_catalog_url("https://www.costco.com.tw:8443/rest/v2/taiwan/products/search")


def test_complete_true_and_false_conditions(tmp_path: Path) -> None:
    # Case 1: 99% threshold met (99 of 100) -> complete=True
    clock = FakeClock()
    products_99 = [_make_product(f"C{i}") for i in range(99)] + [{"name": "missing code"}]
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 100}, "products": products_99}
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now(second=1))
    res_99 = crawler.crawl(tmp_path)
    assert res_99.unique_products == 99
    assert res_99.skipped == 1
    assert res_99.complete is True

    # Case 2: 98% (< 99%) -> complete=False
    products_98 = [_make_product(f"C{i}") for i in range(98)]
    session2 = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 100}, "products": products_98}
        ),
        clock,
    )
    crawler2 = CatalogCrawler(session=session2, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now(second=2))
    res_98 = crawler2.crawl(tmp_path)
    assert res_98.complete is False

    # Case 3: max_pages stopped the run -> complete=False
    session3 = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={
                "pagination": {"totalPages": 5, "totalResults": 5},
                "products": [_make_product("X1")],
            }
        ),
        clock,
    )
    crawler3 = CatalogCrawler(session=session3, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now(second=3))
    res_mp = crawler3.crawl(tmp_path, max_pages=1)
    assert res_mp.stop_reason == "max_pages_reached"
    assert res_mp.complete is False

    # Case 4: totalResults == 0 -> complete=False (never report complete when in doubt)
    session4 = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 0}, "products": []}
        ),
        clock,
    )
    crawler4 = CatalogCrawler(session=session4, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now(second=4))
    res_zero = crawler4.crawl(tmp_path)
    assert res_zero.complete is False


def test_interruption_leaves_no_finished_file_and_never_overwrites(tmp_path: Path) -> None:
    clock = FakeClock()

    def interrupting_handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        if params["currentPage"] == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 2, "totalResults": 2},
                    "products": [_make_product("P0")],
                }
            )
        raise KeyboardInterrupt("user aborted")

    session = FakeSession(interrupting_handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())

    with pytest.raises(KeyboardInterrupt):
        crawler.crawl(tmp_path)

    # Neither final files nor leftover temp files exist
    assert list(tmp_path.iterdir()) == []

    # Now perform a real run, then verify a second run with the same run_id refuses to overwrite
    ok_session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("P0")]}
        ),
        clock,
    )
    fixed_dt = datetime(2026, 12, 11, 20, 30, 0, tzinfo=TAIPEI_TZ)
    ok_crawler = CatalogCrawler(session=ok_session, clock=clock, sleep=clock.sleep, now_fn=lambda: fixed_dt)
    first = ok_crawler.crawl(tmp_path)
    original_bytes = first.snapshot_path.read_bytes()

    with pytest.raises(FileExistsError):
        ok_crawler.crawl(tmp_path)

    assert first.snapshot_path.read_bytes() == original_bytes


def test_delay_validation_and_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clock = FakeClock()
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("P0")]}
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())

    # CatalogCrawler rejects delay < 1.5
    with pytest.raises(ValueError, match="1.5"):
        crawler.crawl(tmp_path, delay_seconds=1.49)
    with pytest.raises(ValueError, match="1.5"):
        crawler.crawl(tmp_path, delay_seconds=0.0)
    with pytest.raises(ValueError, match="1.5"):
        crawler.crawl(tmp_path, delay_seconds=float("nan"))

    # CLI parser rejects --delay < 1.5 with clear error
    with pytest.raises(SystemExit) as exc_info:
        main(["crawl-all", "--delay", "1.0", "--out", str(tmp_path)])
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "1.5" in err

    # CLI returns exit code 0 when complete and prints Traditional Chinese summary
    parser = build_parser()
    args_ok = parser.parse_args(["crawl-all", "--out", str(tmp_path), "--delay", "1.5"])
    code_ok = _cmd_crawl_all(parser, args_ok, crawler=crawler)
    out_ok = capsys.readouterr().out
    assert code_ok == 0
    assert "完整" in out_ok
    assert "全目錄抓取結果" in out_ok

    # CLI returns exit code 2 when incomplete
    bad_session = FakeSession(lambda u, p, t, r: FakeResponse(status_code=403), clock)
    bad_crawler = CatalogCrawler(
        session=bad_session,
        clock=clock,
        sleep=clock.sleep,
        now_fn=_fixed_taipei_now(second=10),
    )
    args_inc = parser.parse_args(["crawl-all", "--out", str(tmp_path)])
    code_inc = _cmd_crawl_all(parser, args_inc, crawler=bad_crawler)
    out_inc = capsys.readouterr().out
    assert code_inc == 3
    assert "不完整" in out_inc


def test_connection_error_retries_three_times_then_continues(tmp_path: Path) -> None:
    clock = FakeClock(start=-50.0)  # Also exercises negative monotonic clock values

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        page = params["currentPage"]
        if page == 0:
            return FakeResponse(
                json_data={
                    "pagination": {"totalPages": 3, "totalResults": 3},
                    "products": [_make_product("P0")],
                }
            )
        if page == 1:
            return requests.ConnectionError("connection reset")
        return FakeResponse(
            json_data={
                "pagination": {"totalPages": 3, "totalResults": 3},
                "products": [_make_product("P2")],
            }
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.request_count == 5  # 1 (p0) + 3 (p1 retries) + 1 (p2)
    assert result.pages_fetched == 2
    assert len(result.pages_failed) == 1
    assert result.pages_failed[0]["page"] == 1
    assert "ConnectionError" in result.pages_failed[0]["error"]
    assert "3 attempts" in result.pages_failed[0]["error"]
    assert result.complete is False

    # Verify first request did not spuriously sleep despite negative monotonic clock
    assert session.calls[0]["started_at"] == -50.0
    starts = [c["started_at"] for c in session.calls]
    assert all(starts[i] - starts[i - 1] >= 1.5 - 1e-9 for i in range(1, len(starts)))


def test_main_crawl_all_exits_3_when_incomplete_and_0_when_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = FakeClock()

    def make_crawler_complete() -> CatalogCrawler:
        session = FakeSession(
            lambda u, p, t, r: FakeResponse(
                json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("OK")]}
            ),
            clock,
        )
        return CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now(second=1))

    monkeypatch.setattr("costco_tracker.cli.CatalogCrawler", make_crawler_complete)
    main(["crawl-all", "--out", str(tmp_path)])
    assert "完整" in capsys.readouterr().out

    def make_crawler_incomplete() -> CatalogCrawler:
        session = FakeSession(lambda u, p, t, r: FakeResponse(status_code=403), clock)
        return CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now(second=2))

    monkeypatch.setattr("costco_tracker.cli.CatalogCrawler", make_crawler_incomplete)
    with pytest.raises(SystemExit) as exc_info:
        main(["crawl-all", "--out", str(tmp_path)])
    assert exc_info.value.code == 3
    assert "不完整" in capsys.readouterr().out


# === Review item 1a: empty page or page with no new valid products counts as failed ===


def test_empty_page_inside_expected_range_counts_as_failed(tmp_path: Path) -> None:
    clock = FakeClock()
    pages = {
        0: {
            "pagination": {"totalPages": 3, "totalResults": 100},
            "products": [_make_product(f"P{i}") for i in range(99)],
        },
        1: {
            "pagination": {"totalPages": 3, "totalResults": 100},
            "products": [],
        },
        2: {
            "pagination": {"totalPages": 3, "totalResults": 100},
            "products": [_make_product("P99")],
        },
    }
    session = FakeSession(lambda u, p, t, r: FakeResponse(json_data=pages[p["currentPage"]]), clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.unique_products == 100
    assert result.pages_fetched == 2
    assert [f["page"] for f in result.pages_failed] == [1]
    assert result.complete is False


def test_page_with_only_duplicates_or_unusable_products_counts_as_failed(tmp_path: Path) -> None:
    clock = FakeClock()
    pages = {
        0: {
            "pagination": {"totalPages": 3, "totalResults": 2},
            "products": [_make_product("P0"), _make_product("P1")],
        },
        1: {
            # Only repeats of already-seen products
            "pagination": {"totalPages": 3, "totalResults": 2},
            "products": [_make_product("P0")],
        },
        2: {
            # Only unusable (no code) products
            "pagination": {"totalPages": 3, "totalResults": 2},
            "products": [{"name": "no code"}],
        },
    }
    session = FakeSession(lambda u, p, t, r: FakeResponse(json_data=pages[p["currentPage"]]), clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.pages_fetched == 1
    assert [f["page"] for f in result.pages_failed] == [1, 2]
    assert result.duplicates == 1
    assert result.skipped == 1
    assert result.complete is False


# === Review item 1b: monotonic largest totals, no drop allowed for complete, invalid pagination fails page ===


def test_totals_dropping_mid_run_keeps_largest_and_marks_incomplete(tmp_path: Path) -> None:
    clock = FakeClock()
    pages = {
        0: {
            "pagination": {"totalPages": 3, "totalResults": 3},
            "products": [_make_product("P0")],
        },
        1: {
            # Catalog reports smaller totalPages=1, totalResults=1 mid-run!
            "pagination": {"totalPages": 1, "totalResults": 1},
            "products": [_make_product("P1")],
        },
        2: {
            "pagination": {"totalPages": 3, "totalResults": 3},
            "products": [_make_product("P2")],
        },
    }
    session = FakeSession(lambda u, p, t, r: FakeResponse(json_data=pages[p["currentPage"]]), clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    # Must keep paging to largest totalPages=3, retain largest totals, and NOT be complete
    assert result.pages_expected == 3
    assert result.total_results == 3
    assert result.pages_fetched == 3
    assert result.unique_products == 3
    assert result.complete is False


def test_page_without_valid_positive_pagination_counts_as_failed(tmp_path: Path) -> None:
    clock = FakeClock()
    pages = {
        0: {
            "pagination": {"totalPages": 2, "totalResults": 2},
            "products": [_make_product("P0")],
        },
        1: {
            # Missing/zero pagination must fail the page
            "pagination": {"totalPages": 0, "totalResults": 2},
            "products": [_make_product("P1")],
        },
    }
    session = FakeSession(lambda u, p, t, r: FakeResponse(json_data=pages[p["currentPage"]]), clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.pages_fetched == 1
    assert [f["page"] for f in result.pages_failed] == [1]
    assert result.complete is False


# === Review item 2: odd values return null + per-product safety net around parse and write ===


def test_extreme_odd_values_return_null_without_crashing(tmp_path: Path) -> None:
    # Direct helper checks
    assert convert_utc_to_taipei_iso("9999-12-31T23:59:59.999Z") is None
    assert parse_product_url("https://[bad/path/p/123") is None
    assert parse_image_url([{"format": "product", "imageType": "PRIMARY", "url": "https://[bad/img.jpg"}]) is None

    odd_product = _make_product(
        "ODD1",
        name="bad\ud800surrogate",
        englishName="ok",
        url="https://[bad/Food/Item/p/ODD1",
        images=[{"format": "product", "imageType": "PRIMARY", "url": "https://[bad/a.jpg"}],
        price={"value": 10**400, "currencyIso": "TWD"},
        basePrice={"value": 10**400, "currencyIso": "TWD"},
        couponDiscount={
            "discountValue": 10**400,
            "discountStartDate": "9999-12-31T23:59:59.999Z",
            "discountEndDate": "9999-12-31T23:59:59.999Z",
        },
    )
    rec = parse_catalog_product(odd_product)
    assert rec is not None
    assert rec["name"] is None
    assert rec["url"] is None
    assert rec["image_url"] is None
    assert rec["price"] is None
    assert rec["base_price"] is None
    assert rec["discount_amount"] is None
    assert rec["promo_start"] is None
    assert rec["promo_end"] is None

    # End-to-end crawl with odd product still succeeds cleanly and writes UTF-8
    clock = FakeClock()
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [odd_product]}
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)
    assert result.unique_products == 1
    assert result.complete is True
    records = _read_jsonl_gz(result.snapshot_path)
    assert records[0]["code"] == "ODD1"


def test_per_product_safety_net_on_parse_and_write_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    real_parse = parse_catalog_product

    def buggy_parse(item: Any) -> dict[str, Any] | None:
        if isinstance(item, dict) and item.get("code") == "BOOM_PARSE":
            raise RuntimeError("unexpected parse crash")
        if isinstance(item, dict) and item.get("code") == "BOOM_WRITE":
            # Lone surrogate slipping past parse into write
            return {"code": "BOOM_WRITE", "name": "lone\ud800surrogate"}
        return real_parse(item)

    monkeypatch.setattr("costco_tracker.catalog.parse_catalog_product", buggy_parse)

    products = [_make_product(f"OK{i}") for i in range(100)] + [
        _make_product("BOOM_PARSE"),
        _make_product("BOOM_WRITE"),
    ]
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 100}, "products": products}
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    # All 100 good products collected, 2 errored products skipped, run goes on, cannot be complete
    assert result.unique_products == 100
    assert result.skipped == 2
    assert result.product_error_count == 2
    assert len(result.product_errors) == 2
    assert result.complete is False

    meta = json.loads(result.metadata_path.read_text(encoding="utf-8"))
    assert meta["product_error_count"] == 2
    assert len(meta["product_errors"]) == 2
    assert meta["complete"] is False
    assert len(_read_jsonl_gz(result.snapshot_path)) == 100


# === Review item 3: complete guards isolated with >= 99% unique products + Retry-After 60 vs 61 boundary ===


def test_complete_false_when_ge_99_pct_but_one_failed_page(tmp_path: Path) -> None:
    clock = FakeClock()
    pages = {
        0: {
            "pagination": {"totalPages": 2, "totalResults": 100},
            "products": [_make_product(f"P{i}") for i in range(100)],
        },
        1: None,
    }

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        if params["currentPage"] == 0:
            return FakeResponse(json_data=pages[0])
        return FakeResponse(status_code=404)

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.unique_products == 100
    assert result.total_results == 100
    assert result.pages_failed == [{"page": 1, "error": "HTTP 404"}]
    assert result.complete is False


def test_complete_false_when_ge_99_pct_but_max_pages_cut(tmp_path: Path) -> None:
    clock = FakeClock()
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={
                "pagination": {"totalPages": 2, "totalResults": 100},
                "products": [_make_product(f"P{i}") for i in range(100)],
            }
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path, max_pages=1)

    assert result.unique_products == 100
    assert result.total_results == 100
    assert result.stop_reason == "max_pages_reached"
    assert result.complete is False


def test_complete_false_when_ge_99_pct_but_max_requests_cut(tmp_path: Path) -> None:
    clock = FakeClock()
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={
                "pagination": {"totalPages": 2, "totalResults": 100},
                "products": [_make_product(f"P{i}") for i in range(100)],
            }
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path, max_requests=1)

    assert result.unique_products == 100
    assert result.total_results == 100
    assert result.stop_reason == "max_requests_reached"
    assert result.complete is False


def test_compute_complete_each_guard_independently() -> None:
    base = dict(
        stop_reason="completed",
        pages_expected=2,
        pages_fetched=2,
        pages_failed=[],
        total_results=100,
        unique_products=100,
        totals_decreased=False,
        product_error_count=0,
    )
    assert _compute_complete(**base) is True
    assert _compute_complete(**{**base, "stop_reason": "max_pages_reached"}) is False
    assert _compute_complete(**{**base, "pages_failed": [{"page": 1, "error": "err"}]}) is False
    assert _compute_complete(**{**base, "pages_fetched": 1}) is False
    assert _compute_complete(**{**base, "unique_products": 98}) is False
    assert _compute_complete(**{**base, "totals_decreased": True}) is False
    assert _compute_complete(**{**base, "product_error_count": 1}) is False


def test_retry_after_exact_boundary_60_waits_61_stops(tmp_path: Path) -> None:
    # 60 s waits and succeeds
    clock60 = FakeClock(start=0.0)
    hits = {"n": 0}

    def handler60(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        hits["n"] += 1
        if hits["n"] == 1:
            return FakeResponse(status_code=429, headers={"Retry-After": "60"})
        return FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("OK")]}
        )

    session60 = FakeSession(handler60, clock60)
    crawler60 = CatalogCrawler(session=session60, clock=clock60, sleep=clock60.sleep, now_fn=_fixed_taipei_now(second=1))
    res60 = crawler60.crawl(tmp_path)
    assert res60.complete is True
    assert session60.calls[1]["started_at"] - session60.calls[0]["started_at"] == pytest.approx(60.0)

    # 61 s ends immediately without sleeping
    clock61 = FakeClock(start=0.0)
    session61 = FakeSession(
        lambda u, p, t, r: FakeResponse(status_code=429, headers={"Retry-After": "61"}),
        clock61,
    )
    crawler61 = CatalogCrawler(session=session61, clock=clock61, sleep=clock61.sleep, now_fn=_fixed_taipei_now(second=2))
    res61 = crawler61.crawl(tmp_path)
    assert res61.complete is False
    assert res61.stop_reason == "retry_after_exceeded"
    assert res61.request_count == 1
    assert clock61.sleeps == []


# === Review item 4: Honour Retry-After on 503 ===


def test_503_honours_retry_after_and_aborts_above_60s(tmp_path: Path) -> None:
    # 503 with Retry-After: 15 waits 15s then succeeds
    clock1 = FakeClock(start=0.0)
    hits = {"n": 0}

    def handler_ok(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        hits["n"] += 1
        if hits["n"] == 1:
            return FakeResponse(status_code=503, headers={"Retry-After": "15"})
        return FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("OK")]}
        )

    session1 = FakeSession(handler_ok, clock1)
    crawler1 = CatalogCrawler(session=session1, clock=clock1, sleep=clock1.sleep, now_fn=_fixed_taipei_now(second=1))
    res1 = crawler1.crawl(tmp_path)
    assert res1.complete is True
    assert session1.calls[1]["started_at"] - session1.calls[0]["started_at"] == pytest.approx(15.0)

    # 503 with Retry-After: 61 ends run immediately without sleeping
    clock2 = FakeClock(start=0.0)
    session2 = FakeSession(
        lambda u, p, t, r: FakeResponse(status_code=503, headers={"Retry-After": "61"}),
        clock2,
    )
    crawler2 = CatalogCrawler(session=session2, clock=clock2, sleep=clock2.sleep, now_fn=_fixed_taipei_now(second=2))
    res2 = crawler2.crawl(tmp_path)
    assert res2.complete is False
    assert res2.stop_reason == "retry_after_exceeded"
    assert res2.request_count == 1
    assert clock2.sleeps == []


# === Review item 5: Retry ChunkedEncodingError / mid-body transport errors ===


def test_chunked_encoding_error_retries_within_attempts_spacing_and_cap(tmp_path: Path) -> None:
    clock = FakeClock(start=0.0)
    hits = {"n": 0}

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        hits["n"] += 1
        if hits["n"] <= 2:
            return requests.exceptions.ChunkedEncodingError("connection broken mid-body")
        return FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("OK")]}
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path, max_requests=5)

    assert result.complete is True
    assert result.request_count == 3
    starts = [c["started_at"] for c in session.calls]
    assert starts[1] - starts[0] >= 1.5
    assert starts[2] - starts[1] > starts[1] - starts[0]


# === Review item 6: Malformed Location ValueError on session.get fails page cleanly ===


def test_malformed_redirect_location_value_error_fails_page_and_continues(tmp_path: Path) -> None:
    clock = FakeClock()

    def handler(url: str, params: dict[str, Any], timeout: float | None, allow_redirects: bool):
        page = params["currentPage"]
        if page == 0:
            return FakeResponse(
                json_data={"pagination": {"totalPages": 3, "totalResults": 3}, "products": [_make_product("P0")]}
            )
        if page == 1:
            return ValueError("Invalid IPv6 URL")
        return FakeResponse(
            json_data={"pagination": {"totalPages": 3, "totalResults": 3}, "products": [_make_product("P2")]}
        )

    session = FakeSession(handler, clock)
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert result.pages_fetched == 2
    assert len(result.pages_failed) == 1
    assert result.pages_failed[0]["page"] == 1
    assert "Invalid IPv6 URL" in result.pages_failed[0]["error"]
    assert result.complete is False


# === Review items 7 & 8: Publish without hard links, run.json last, mode 0644 ===


def test_publish_works_without_hard_links_sets_0644_and_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_hardlinks(src: Any, dst: Any) -> None:
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr(os, "link", no_hardlinks)

    clock = FakeClock()
    fixed_dt = datetime(2026, 12, 11, 20, 30, 0, tzinfo=TAIPEI_TZ)
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("P0")]}
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=lambda: fixed_dt)
    result = crawler.crawl(tmp_path)

    assert result.complete is True
    assert result.snapshot_path.exists()
    assert result.metadata_path.exists()
    assert stat.S_IMODE(result.snapshot_path.stat().st_mode) == 0o644
    assert stat.S_IMODE(result.metadata_path.stat().st_mode) == 0o644
    assert len(_read_jsonl_gz(result.snapshot_path)) == 1

    # Never overwrites existing run even without hard links
    with pytest.raises(FileExistsError):
        crawler.crawl(tmp_path)


def test_normal_publish_sets_0644_and_publishes_run_json_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[str] = []
    real_publish = __import__(
        "costco_tracker.catalog", fromlist=["_publish_file_without_overwrite"]
    )._publish_file_without_overwrite

    def tracking_publish(tmp_path_arg: Path, final_path_arg: Path) -> None:
        published.append(final_path_arg.name)
        real_publish(tmp_path_arg, final_path_arg)

    monkeypatch.setattr("costco_tracker.catalog._publish_file_without_overwrite", tracking_publish)

    clock = FakeClock()
    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("P0")]}
        ),
        clock,
    )
    crawler = CatalogCrawler(session=session, clock=clock, sleep=clock.sleep, now_fn=_fixed_taipei_now())
    result = crawler.crawl(tmp_path)

    assert published == [f"{result.run_id}.jsonl.gz", f"{result.run_id}.run.json"]
    assert stat.S_IMODE(result.snapshot_path.stat().st_mode) == 0o644
    assert stat.S_IMODE(result.metadata_path.stat().st_mode) == 0o644


def test_programming_value_error_outside_session_get_is_not_swallowed(tmp_path: Path) -> None:
    def broken_clock() -> float:
        raise ValueError("bug in caller clock")

    session = FakeSession(
        lambda u, p, t, r: FakeResponse(
            json_data={"pagination": {"totalPages": 1, "totalResults": 1}, "products": [_make_product("P0")]}
        ),
        FakeClock(),
    )
    crawler = CatalogCrawler(session=session, clock=broken_clock, sleep=lambda s: None, now_fn=_fixed_taipei_now())
    with pytest.raises(ValueError, match="bug in caller clock"):
        crawler.crawl(tmp_path)


# === Review item 9: Strict URL checks for url and image_url ===


def test_strict_url_and_image_url_validation() -> None:
    # Backslash, whitespace, control chars, user:password, fake subdomains rejected
    bad_urls = [
        "https://www.costco.com.tw\\evil.com/p/1",
        "/Food\\Snacks/p/1",
        "https://www.costco.com.tw/p/1 2",
        "https://www.costco.com.tw/p/1\x00",
        "https://www.costco.com.tw/p/1\x7f",
        "https://user:pass@www.costco.com.tw/p/1",
        "https://user@www.costco.com.tw/p/1",
        "https://.costco.com.tw/p/1",
        "https://a..costco.com.tw/p/1",
        "https://evil.example.com/img.jpg",
        "https://[bad/img.jpg",
    ]
    for bad in bad_urls:
        assert parse_product_url(bad) is None, f"url should be rejected: {bad!r}"
        assert (
            parse_image_url([{"format": "product", "imageType": "PRIMARY", "url": bad}]) is None
        ), f"image_url should be rejected: {bad!r}"

    # Exact costco.com.tw and true subdomain accepted for both
    for good in [
        "https://costco.com.tw/medias/a.jpg",
        "https://www.costco.com.tw/medias/a.jpg",
        "https://cdn.costco.com.tw/medias/a.jpg",
        "/medias/sys_master/images/a.jpg",
    ]:
        assert parse_product_url(good) is not None
        assert parse_image_url([{"format": "product", "imageType": "PRIMARY", "url": good}]) is not None


# === Review item 11: default session has trust_env = False ===


def test_default_session_disables_trust_env() -> None:
    crawler = CatalogCrawler()
    assert crawler.session.trust_env is False
