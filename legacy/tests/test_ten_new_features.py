import json
from datetime import date, datetime, timedelta
from pathlib import Path

from costco_tracker_legacy.backfill import _parse_datetime, backfill_from_raw
from costco_tracker_legacy.crawler import CostcoCrawler
from costco_tracker_legacy.dashboard_v2 import generate_dashboard_v2_html
from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.schema_guard import run_schema_drift_guard
from costco_tracker_legacy.storage import SQLiteStore


def _snap(
    sku: str,
    name: str,
    price: float | None,
    crawled_at: datetime,
    category: str = "咖啡",
    promo_start: str | None = None,
    promo_end: str | None = None,
    promo_discount: float | None = None,
) -> ProductSnapshot:
    return ProductSnapshot(
        name=name,
        sku=sku,
        price=price,
        category=category,
        product_url=f"https://www.costco.com.tw/p/{sku}",
        image_url=None,
        crawled_at=crawled_at,
        brand="BrandX",
        currency="TWD",
        promo_start=promo_start,
        promo_end=promo_end,
        promo_discount=promo_discount,
    )


def test_historical_low_unit_price_promo_forecast_and_seasonality(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        now = datetime.now().replace(hour=8, minute=0, second=0, microsecond=0)
        day1 = now - timedelta(days=2)
        day2 = now - timedelta(days=1)
        day3 = now
        promo_end = (date.today() + timedelta(days=3)).isoformat() + "T15:59:59.999Z"
        promo_start = (date.today() - timedelta(days=2)).isoformat() + "T00:00:00.000Z"

        store.save_snapshots(
            [
                _snap("10001", "BrandX 咖啡豆 500公克 X 2入", 300, day1, category="咖啡"),
                _snap("10001", "BrandX 咖啡豆 500公克 X 2入", 280, day2, category="咖啡"),
                _snap("10001", "BrandX 咖啡豆 500公克 X 2入", 260, day3, category="咖啡"),
                _snap("10002", "BrandX 牛奶 1公升 X 2入", 200, day3, category="飲料"),
                _snap("10003", "BrandX 耳機 2入", 1000, day3, category="耳機、麥克風"),
                _snap(
                    "10004",
                    "BrandX 餅乾 24公克 X 10入",
                    300,
                    day3,
                    category="餅乾、洋芋片",
                    promo_start=promo_start,
                    promo_end=promo_end,
                    promo_discount=60,
                ),
            ]
        )

        lows = store.get_historical_lows(only_new_lows=True)
        assert any(row["sku"] == "10001" and row["is_new_low"] for row in lows)

        unit = store.get_unit_price_report(limit=20)
        sku_set = {row["sku"] for row in unit}
        assert "10001" in sku_set
        assert "10002" in sku_set

        promos = store.get_promo_windows(days=7)
        assert any(row["sku"] == "10004" and row["status"] in {"active", "upcoming"} for row in promos)

        forecast = store.get_price_forecast(days_ahead=7, lookback_days=10, limit=20)
        row_10001 = next((row for row in forecast if row["sku"] == "10001"), None)
        assert row_10001 is not None
        assert row_10001["trend"] in {"up", "down", "flat"}
        assert row_10001["model"] in {"wma", "median3", "naive", "linear"}

        seasonality = store.get_category_seasonality(years=2, limit=20)
        assert len(seasonality) >= 1
    finally:
        store.close()


def test_unit_price_parses_star_multiplier(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        now = datetime.now().replace(microsecond=0)
        store.save_snapshots(
            [
                _snap(
                    "19901",
                    "Test 餅乾 27公克*54包 共1458公克",
                    300,
                    now,
                    category="餅乾、洋芋片",
                )
            ]
        )
        rows = store.get_unit_price_report(limit=10)
        target = next((row for row in rows if row["sku"] == "19901"), None)
        assert target is not None
        assert target["quantity"] == 1458
        assert target["unit_price_label"] == "per_100g"
    finally:
        store.close()


def test_keyword_performance_and_alert_cooldown(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        now = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
        store.save_snapshots([_snap("20001", "BrandX 咖啡豆", 500, now - timedelta(days=2), category="咖啡")])
        store.save_snapshots([_snap("20001", "BrandX 咖啡豆", 400, now - timedelta(days=1), category="咖啡")])
        store.save_snapshots([_snap("20002", "BrandX 咖啡膠囊", 200, now, category="咖啡")])
        store.add_keyword_subscription("咖啡")

        perf = store.get_keyword_performance(days=30, limit=10)
        row = next((x for x in perf if x["keyword"] == "咖啡"), None)
        assert row is not None
        assert row["drop_hits"] >= 1
        assert row["new_hits"] >= 1

        store.log_alert_dispatch("daily_alert:2026-03-19", "discord", "abc")
        assert store.is_alert_in_cooldown("daily_alert:2026-03-19", "discord", cooldown_minutes=60, message_hash="abc")
        assert len(store.list_alert_dispatch(limit=10)) >= 1
        removed = store.cleanup_alert_dispatch(older_than_days=0)
        assert removed >= 0
    finally:
        store.close()


def test_schema_drift_backfill_and_dashboard_v2(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True)
    raw_file = raw_dir / "sample.json"
    payload = {
        "fetched_at": "2026-03-10T08:00:00",
        "params": {"query": ":relevance:category:90206"},
        "payload": {
            "products": [
                {
                    "name": "BrandY 咖啡豆 1公斤",
                    "code": "30001",
                    "url": "/p/30001",
                    "price": {"value": 599, "currencyIso": "TWD"},
                    "categories": [{"name": "咖啡"}],
                    "stock": {"stockLevelStatus": "inStock"},
                    "newFieldForDrift": {"nested": 1},
                }
            ]
        },
    }
    raw_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    baseline = tmp_path / "baseline.json"
    first = run_schema_drift_guard(raw_dir, baseline, update_baseline=True)
    assert first["baseline_updated"] is True
    second = run_schema_drift_guard(raw_dir, baseline, update_baseline=False)
    assert second["status"] == "OK"

    store = SQLiteStore(tmp_path / "backfill.db")
    try:
        crawler = CostcoCrawler()
        report = backfill_from_raw(
            store=store,
            crawler=crawler,
            raw_path=raw_dir,
            start_date=date(2026, 3, 10),
            end_date=date(2026, 3, 10),
        )
        assert report["files_used"] >= 1
        assert report["snapshots_parsed"] >= 1

        dashboard = generate_dashboard_v2_html(store, tmp_path / "dashboard_v2.html", days=30, max_rows=300)
        html = dashboard.read_text(encoding="utf-8")
        assert "Dashboard V2" in html
        assert "Interactive search/filter" in html
    finally:
        store.close()


def test_dashboard_v2_escapes_untrusted_values(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "xss.db")
    try:
        now = datetime.now().replace(microsecond=0)
        store.save_snapshots(
            [
                ProductSnapshot(
                    name='<img src=x onerror=alert(1)>',
                    sku="xss01",
                    price=123.0,
                    category='測試"><script>alert(1)</script>',
                    product_url="javascript:alert(1)",
                    image_url=None,
                    crawled_at=now,
                    brand='B"><svg onload=alert(2)>',
                    currency="TWD",
                )
            ]
        )
        dashboard = generate_dashboard_v2_html(store, tmp_path / "dashboard_v2_xss.html", days=7, max_rows=50)
        html = dashboard.read_text(encoding="utf-8")
        assert "const esc = (v)" in html
        assert "safeHref(r.product_url)" in html
        assert "esc(r.name)" in html
        assert "document.createElement(\"option\")" in html
        assert 'href="${r.product_url}"' not in html
    finally:
        store.close()


def test_backfill_parse_datetime_converts_to_taipei() -> None:
    dt = _parse_datetime("2026-03-10T00:00:00+00:00")
    assert dt is not None
    assert dt.isoformat(timespec="seconds") == "2026-03-10T08:00:00"


def test_schema_guard_skips_large_file(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw_guard"
    raw_dir.mkdir(parents=True)
    (raw_dir / "big.json").write_text("X" * 6_000_000, encoding="utf-8")
    baseline = tmp_path / "baseline_guard.json"
    report = run_schema_drift_guard(raw_dir, baseline, update_baseline=False)
    assert report["scanned_files"] == 1
    assert report["skipped_large_files"] == 1


def test_forecast_backtest_reaches_low_mape(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "forecast_backtest.db")
    try:
        now = datetime.now().replace(hour=8, minute=0, second=0, microsecond=0)
        prices = [500.0, 420.0, 339.0, 380.0, 350.0, 360.0]
        snaps = []
        for idx, price in enumerate(prices):
            snaps.append(
                _snap(
                    sku="bt01",
                    name="BrandX 測試咖啡豆",
                    price=price,
                    crawled_at=now + timedelta(minutes=idx),
                    category="咖啡",
                )
            )
        store.save_snapshots(snaps)
        report = store.backtest_price_forecast(
            days_ahead=1,
            lookback_days=30,
            segment="all",
            min_train_points=3,
            use_daily=False,
        )
        assert report["sample_count"] >= 1
        assert report["overall_mape"] is not None
        assert report["overall_mape"] < 15.0
    finally:
        store.close()
