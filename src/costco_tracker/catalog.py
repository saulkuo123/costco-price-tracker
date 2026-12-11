from __future__ import annotations

import gzip
import json
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import requests

from .crawler import USER_AGENT

CATALOG_ENDPOINT = "https://www.costco.com.tw/rest/v2/taiwan/products/search"
CATALOG_HOST = "www.costco.com.tw"
CATALOG_BASE_URL = "https://www.costco.com.tw"
TAIPEI_TZ = ZoneInfo("Asia/Taipei")

MIN_DELAY_SECONDS = 1.5
DEFAULT_MAX_REQUESTS = 150
DEFAULT_PAGE_SIZE = 100
DEFAULT_TIMEOUT = 20.0
MAX_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 60.0
MAX_CONSECUTIVE_FAILURES = 5

_SORT_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(slots=True)
class CatalogRunResult:
    run_id: str
    started_at: str
    finished_at: str
    sort: str
    page_size: int
    delay_seconds: float
    max_requests: int
    max_pages: int | None
    request_count: int
    pages_expected: int | None
    pages_fetched: int
    pages_failed: list[dict[str, Any]]
    total_results: int | None
    unique_products: int
    duplicates: int
    skipped: int
    stop_reason: str
    complete: bool
    snapshot_path: Path
    metadata_path: Path

    def to_metadata_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "sort": self.sort,
            "page_size": self.page_size,
            "delay_seconds": self.delay_seconds,
            "max_requests": self.max_requests,
            "max_pages": self.max_pages,
            "request_count": self.request_count,
            "pages_expected": self.pages_expected,
            "pages_fetched": self.pages_fetched,
            "pages_failed": list(self.pages_failed),
            "total_results": self.total_results,
            "unique_products": self.unique_products,
            "duplicates": self.duplicates,
            "skipped": self.skipped,
            "stop_reason": self.stop_reason,
            "complete": self.complete,
            "snapshot_file": self.snapshot_path.name,
        }


def validate_catalog_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"catalog crawler requires https URL, got: {url!r}")
    if parsed.netloc.lower() != CATALOG_HOST:
        raise ValueError(f"catalog crawler requires host {CATALOG_HOST}, got: {parsed.netloc!r}")


def _validate_delay(delay_seconds: float) -> float:
    if isinstance(delay_seconds, bool) or not isinstance(delay_seconds, (int, float)):
        raise ValueError(f"delay must be a number >= {MIN_DELAY_SECONDS}, got: {delay_seconds!r}")
    value = float(delay_seconds)
    if not math.isfinite(value) or value < MIN_DELAY_SECONDS:
        raise ValueError(
            f"delay must be at least {MIN_DELAY_SECONDS} seconds (got {delay_seconds})"
        )
    return value


def _validate_positive_int(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer (got {value!r})")
    return value


def _validate_sort(sort: str) -> str:
    if not isinstance(sort, str):
        raise ValueError(f"sort must be a non-empty string (got {sort!r})")
    cleaned = sort.strip()
    if not cleaned or not _SORT_PATTERN.match(cleaned):
        raise ValueError(f"invalid sort value: {sort!r}")
    return cleaned


def _as_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None
    return None


def _as_nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _as_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _has_disallowed_url_chars(text: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 for ch in text)


def parse_product_url(raw_url: Any) -> str | None:
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned or _has_disallowed_url_chars(cleaned):
        return None
    lower = cleaned.lower()
    if not (cleaned.startswith("/") or lower.startswith("https://")):
        return None
    candidate = urljoin(CATALOG_BASE_URL, cleaned)
    parsed = urlparse(candidate)
    if parsed.scheme.lower() != "https":
        return None
    host = (parsed.hostname or "").lower()
    if not (host == "costco.com.tw" or host.endswith(".costco.com.tw")):
        return None
    return candidate


def extract_category_path(product_url: str | None) -> list[str]:
    if not product_url:
        return []
    parsed = urlparse(product_url)
    parts = [unquote(seg) for seg in parsed.path.split("/") if seg]
    if "p" not in parts:
        return []
    p_idx = len(parts) - 1 - parts[::-1].index("p")
    if p_idx <= 1:
        return []
    categories = parts[: p_idx - 1]
    if categories == ["c"]:
        return []
    return categories


def _normalize_https_image_url(raw_url: Any) -> str | None:
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned or _has_disallowed_url_chars(cleaned):
        return None
    lower = cleaned.lower()
    if not (cleaned.startswith("/") or lower.startswith("https://")):
        return None
    candidate = urljoin(CATALOG_BASE_URL, cleaned)
    parsed = urlparse(candidate)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    return candidate


def parse_image_url(images: Any) -> str | None:
    if not isinstance(images, list):
        return None

    best_rank = 99
    best_url: str | None = None
    for item in images:
        if not isinstance(item, dict):
            continue
        candidate = _normalize_https_image_url(item.get("url"))
        if not candidate:
            continue
        image_type = _as_str(item.get("imageType"))
        fmt = _as_str(item.get("format"))
        is_primary = image_type is not None and image_type.upper() == "PRIMARY"
        fmt_lower = fmt.lower() if fmt else ""
        if is_primary and fmt_lower == "product":
            rank = 0
        elif is_primary and fmt_lower == "product-webp":
            rank = 1
        elif is_primary and fmt_lower == "results":
            rank = 2
        elif is_primary:
            rank = 3
        else:
            rank = 4
        if rank < best_rank:
            best_rank = rank
            best_url = candidate
            if best_rank == 0:
                break
    return best_url


def convert_utc_to_taipei_iso(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(TAIPEI_TZ).isoformat(timespec="seconds")


def parse_retry_after(raw_value: Any, now_utc: datetime) -> float | None:
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt.astimezone(timezone.utc) - now_utc).total_seconds())
    if math.isnan(seconds):
        return None
    if math.isinf(seconds):
        return float("inf") if seconds > 0 else None
    return max(0.0, seconds)


def parse_catalog_product(product: Any) -> dict[str, Any] | None:
    if not isinstance(product, dict):
        return None

    raw_code = product.get("code")
    if isinstance(raw_code, bool) or raw_code is None:
        return None
    if isinstance(raw_code, (str, int)):
        code = str(raw_code).strip()
    else:
        return None
    if not code:
        return None

    url = parse_product_url(product.get("url"))
    category_path = extract_category_path(url)
    image_url = parse_image_url(product.get("images"))

    price_obj = product.get("price") if isinstance(product.get("price"), dict) else {}
    base_price_obj = product.get("basePrice") if isinstance(product.get("basePrice"), dict) else {}
    discount_price_obj = (
        product.get("discountPrice") if isinstance(product.get("discountPrice"), dict) else {}
    )
    coupon_obj = (
        product.get("couponDiscount") if isinstance(product.get("couponDiscount"), dict) else {}
    )
    stock_obj = product.get("stock") if isinstance(product.get("stock"), dict) else {}
    ppu_obj = product.get("pricePerUnit") if isinstance(product.get("pricePerUnit"), dict) else {}

    price = _as_float(price_obj.get("value"))
    base_price = _as_float(base_price_obj.get("value"))
    currency = _as_str(price_obj.get("currencyIso")) or _as_str(base_price_obj.get("currencyIso"))

    discount_amount = _as_float(coupon_obj.get("discountValue"))
    if discount_amount is None:
        discount_amount = _as_float(discount_price_obj.get("value"))

    promo_start = convert_utc_to_taipei_iso(coupon_obj.get("discountStartDate"))
    if promo_start is None:
        promo_start = convert_utc_to_taipei_iso(product.get("discountStartDate"))

    promo_end = convert_utc_to_taipei_iso(coupon_obj.get("discountEndDate"))
    if promo_end is None:
        promo_end = convert_utc_to_taipei_iso(product.get("discountEndDate"))

    stock_status = _as_str(stock_obj.get("stockLevelStatus"))

    review_count = _as_nonneg_int(product.get("numberOfReviews"))
    raw_rating = _as_float(product.get("averageRating"))
    if review_count == 0 or (review_count is None and raw_rating == 0.0):
        average_rating = None
    else:
        average_rating = raw_rating

    return {
        "code": code,
        "name": _as_str(product.get("name")),
        "english_name": _as_str(product.get("englishName")),
        "url": url,
        "category_path": category_path,
        "image_url": image_url,
        "price": price,
        "base_price": base_price,
        "currency": currency,
        "discount_amount": discount_amount,
        "promo_start": promo_start,
        "promo_end": promo_end,
        "stock_status": stock_status,
        "average_rating": average_rating,
        "review_count": review_count,
        "price_per_unit": _as_float(ppu_obj.get("value")),
        "unit_type": _as_str(product.get("unitType")),
        "warehouse_pickup_only": _as_bool(product.get("warehousePickupOnly")),
        "warehouse_fulfilled": _as_bool(product.get("warehouseFulfilled")),
        "available_for_pickup": _as_bool(product.get("availableForPickup")),
        "purchasable": _as_bool(product.get("purchasable")),
        "hide_price": _as_bool(product.get("hidePriceValue")),
        "is_base_product": _as_bool(product.get("isBaseProduct")),
        "max_order_quantity": _as_nonneg_int(product.get("maxOrderQuantity")),
    }


def _default_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


def _to_taipei(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TAIPEI_TZ)
    return dt.astimezone(TAIPEI_TZ)


def _response_is_redirect(resp: Any) -> bool:
    status = getattr(resp, "status_code", 0)
    if isinstance(status, int) and 300 <= status < 400:
        return True
    if bool(getattr(resp, "is_redirect", False)):
        return True
    if bool(getattr(resp, "is_permanent_redirect", False)):
        return True
    return False


def _header_get(headers: Any, key: str) -> Any:
    if not headers:
        return None
    if hasattr(headers, "get"):
        val = headers.get(key)
        if val is not None:
            return val
    if isinstance(headers, dict):
        lower_key = key.lower()
        for k, v in headers.items():
            if isinstance(k, str) and k.lower() == lower_key:
                return v
    return None


def _compute_complete(
    *,
    stop_reason: str,
    pages_expected: int | None,
    pages_fetched: int,
    pages_failed: list[dict[str, Any]],
    total_results: int | None,
    unique_products: int,
) -> bool:
    if stop_reason != "completed":
        return False
    if pages_expected is None or pages_expected <= 0:
        return False
    if pages_failed:
        return False
    if pages_fetched < pages_expected:
        return False
    if total_results is None or total_results <= 0:
        return False
    return unique_products * 100 >= total_results * 99


def _publish_pair_without_overwrite(
    tmp_snapshot: Path,
    final_snapshot: Path,
    tmp_meta: Path,
    final_meta: Path,
) -> None:
    linked_snapshot = False
    try:
        os.link(tmp_snapshot, final_snapshot)
        linked_snapshot = True
        os.link(tmp_meta, final_meta)
    except BaseException:
        if linked_snapshot:
            final_snapshot.unlink(missing_ok=True)
        raise
    finally:
        tmp_snapshot.unlink(missing_ok=True)
        tmp_meta.unlink(missing_ok=True)


class CatalogCrawler:
    def __init__(
        self,
        *,
        session: Any | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        endpoint: str = CATALOG_ENDPOINT,
    ) -> None:
        validate_catalog_url(endpoint)
        self.endpoint = endpoint
        self.clock = clock
        self.sleep = sleep
        self.now_fn = now_fn or _default_now
        self.timeout = timeout
        if session is not None:
            self.session = session
        else:
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json",
                    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
                }
            )
            self.session = sess

    def crawl(
        self,
        out_dir: str | Path = "data/snapshots",
        *,
        delay_seconds: float = MIN_DELAY_SECONDS,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        max_pages: int | None = None,
        sort: str = "relevance",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> CatalogRunResult:
        delay = _validate_delay(delay_seconds)
        req_cap = _validate_positive_int("max_requests", max_requests)
        page_cap = _validate_positive_int("max_pages", max_pages) if max_pages is not None else None
        per_page = _validate_positive_int("page_size", page_size)
        sort_key = _validate_sort(sort)
        validate_catalog_url(self.endpoint)

        output_root = Path(out_dir)
        output_root.mkdir(parents=True, exist_ok=True)

        started_dt = _to_taipei(self.now_fn())
        run_id = started_dt.strftime("%Y%m%dT%H%M%S")
        started_iso = started_dt.isoformat(timespec="seconds")

        final_snapshot = output_root / f"{run_id}.jsonl.gz"
        final_meta = output_root / f"{run_id}.run.json"
        if final_snapshot.exists() or final_meta.exists():
            raise FileExistsError(
                f"snapshot run {run_id} already exists in {output_root}; refusing to overwrite"
            )

        tmp_snap_fd, tmp_snap_name = tempfile.mkstemp(
            dir=output_root,
            prefix=f".{run_id}.",
            suffix=".jsonl.gz.tmp",
        )
        os.close(tmp_snap_fd)
        tmp_snapshot = Path(tmp_snap_name)

        tmp_meta_fd, tmp_meta_name = tempfile.mkstemp(
            dir=output_root,
            prefix=f".{run_id}.",
            suffix=".run.json.tmp",
        )
        os.close(tmp_meta_fd)
        tmp_meta = Path(tmp_meta_name)

        request_count = 0
        pages_expected: int | None = None
        pages_fetched = 0
        pages_failed: list[dict[str, Any]] = []
        total_results: int | None = None
        unique_products = 0
        duplicates = 0
        skipped = 0
        consecutive_failures = 0
        stop_reason = "completed"

        seen_codes: set[str] = set()
        last_request_start: float | None = None
        next_allowed_start: float | None = None

        def wait_for_slot() -> None:
            nonlocal last_request_start
            now_mono = self.clock()
            min_start = now_mono
            if last_request_start is not None:
                min_start = max(min_start, last_request_start + delay)
            if next_allowed_start is not None and next_allowed_start > min_start:
                min_start = next_allowed_start
            wait = min_start - now_mono
            if wait > 0:
                self.sleep(wait)
            last_request_start = self.clock()

        try:
            with gzip.open(tmp_snapshot, mode="wt", encoding="utf-8") as gz_handle:
                current_page = 0
                while True:
                    if pages_expected is not None and current_page >= pages_expected:
                        stop_reason = "completed"
                        break
                    if page_cap is not None and current_page >= page_cap:
                        stop_reason = "max_pages_reached"
                        break
                    if request_count >= req_cap:
                        stop_reason = "max_requests_reached"
                        break

                    params = {
                        "query": f":{sort_key}",
                        "currentPage": current_page,
                        "pageSize": per_page,
                        "fields": "FULL",
                        "lang": "zh_TW",
                        "curr": "TWD",
                    }

                    payload: dict[str, Any] | None = None
                    page_error: str | None = None
                    abort_reason: str | None = None

                    for attempt in range(MAX_ATTEMPTS):
                        if request_count >= req_cap:
                            abort_reason = "max_requests_reached"
                            if page_error:
                                page_error = (
                                    f"{page_error} (stopped: max_requests={req_cap} reached)"
                                )
                            else:
                                page_error = f"stopped: max_requests={req_cap} reached"
                            break

                        wait_for_slot()
                        request_count += 1

                        try:
                            resp = self.session.get(
                                self.endpoint,
                                params=params,
                                timeout=self.timeout,
                                allow_redirects=False,
                            )
                        except (requests.Timeout, requests.ConnectionError) as exc:
                            page_error = f"{type(exc).__name__}: {exc}"
                            if attempt + 1 < MAX_ATTEMPTS:
                                backoff = delay * (2 ** (attempt + 1))
                                next_allowed_start = max(
                                    (last_request_start or 0.0) + delay,
                                    self.clock() + backoff,
                                )
                                continue
                            page_error = f"{page_error} (after {MAX_ATTEMPTS} attempts)"
                            break
                        except requests.RequestException as exc:
                            page_error = f"{type(exc).__name__}: {exc}"
                            break

                        if _response_is_redirect(resp):
                            location = _header_get(getattr(resp, "headers", None), "Location")
                            suffix = f" -> {location}" if location else ""
                            page_error = f"redirect refused (HTTP {resp.status_code}{suffix})"
                            break

                        resp_url = getattr(resp, "url", None)
                        if isinstance(resp_url, str) and resp_url.strip():
                            try:
                                validate_catalog_url(resp_url)
                            except ValueError as exc:
                                page_error = f"disallowed response URL: {exc}"
                                break

                        status = resp.status_code
                        if status == 403:
                            page_error = "HTTP 403 Forbidden"
                            abort_reason = "http_403"
                            break

                        if status == 429:
                            now_utc = _to_taipei(self.now_fn()).astimezone(timezone.utc)
                            raw_retry = _header_get(getattr(resp, "headers", None), "Retry-After")
                            retry_after = parse_retry_after(raw_retry, now_utc)
                            if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
                                page_error = (
                                    f"HTTP 429 Retry-After {retry_after:g}s exceeds "
                                    f"{int(MAX_RETRY_AFTER_SECONDS)}s limit"
                                )
                                abort_reason = "retry_after_exceeded"
                                break

                            if retry_after is not None:
                                wait_sec = max(retry_after, delay)
                            else:
                                wait_sec = delay * (2 ** (attempt + 1))
                            next_allowed_start = max(
                                (last_request_start or 0.0) + delay,
                                self.clock() + wait_sec,
                            )
                            page_error = "HTTP 429 Too Many Requests"
                            if attempt + 1 < MAX_ATTEMPTS:
                                continue
                            page_error = f"HTTP 429 Too Many Requests (after {MAX_ATTEMPTS} attempts)"
                            break

                        if 500 <= status < 600:
                            page_error = f"HTTP {status}"
                            if attempt + 1 < MAX_ATTEMPTS:
                                backoff = delay * (2 ** (attempt + 1))
                                next_allowed_start = max(
                                    (last_request_start or 0.0) + delay,
                                    self.clock() + backoff,
                                )
                                continue
                            page_error = f"HTTP {status} (after {MAX_ATTEMPTS} attempts)"
                            break

                        if status != 200:
                            page_error = f"HTTP {status}"
                            break

                        try:
                            parsed_json = resp.json()
                        except (ValueError, json.JSONDecodeError) as exc:
                            page_error = f"invalid JSON: {exc}"
                            break

                        if not isinstance(parsed_json, dict) or not isinstance(
                            parsed_json.get("products"), list
                        ):
                            page_error = "invalid JSON payload structure (missing products list)"
                            break

                        payload = parsed_json
                        page_error = None
                        break

                    if payload is not None:
                        consecutive_failures = 0
                        pages_fetched += 1

                        pagination = payload.get("pagination")
                        if isinstance(pagination, dict):
                            new_total_pages = _as_nonneg_int(pagination.get("totalPages"))
                            if new_total_pages is not None:
                                pages_expected = new_total_pages
                            new_total_results = _as_nonneg_int(pagination.get("totalResults"))
                            if new_total_results is not None:
                                total_results = new_total_results

                        raw_products = payload.get("products") or []
                        for item in raw_products:
                            record = parse_catalog_product(item)
                            if record is None:
                                skipped += 1
                                continue
                            code = record["code"]
                            if code in seen_codes:
                                duplicates += 1
                                continue
                            seen_codes.add(code)
                            gz_handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                            unique_products += 1

                        if pages_expected is None and not raw_products:
                            stop_reason = "missing_pagination"
                            break

                        current_page += 1
                        continue

                    pages_failed.append(
                        {"page": current_page, "error": page_error or "unknown error"}
                    )
                    if abort_reason is not None:
                        stop_reason = abort_reason
                        break

                    consecutive_failures += 1
                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        stop_reason = "consecutive_failures"
                        break

                    current_page += 1

            finished_dt = _to_taipei(self.now_fn())
            finished_iso = finished_dt.isoformat(timespec="seconds")

            complete = _compute_complete(
                stop_reason=stop_reason,
                pages_expected=pages_expected,
                pages_fetched=pages_fetched,
                pages_failed=pages_failed,
                total_results=total_results,
                unique_products=unique_products,
            )

            result = CatalogRunResult(
                run_id=run_id,
                started_at=started_iso,
                finished_at=finished_iso,
                sort=sort_key,
                page_size=per_page,
                delay_seconds=delay,
                max_requests=req_cap,
                max_pages=page_cap,
                request_count=request_count,
                pages_expected=pages_expected,
                pages_fetched=pages_fetched,
                pages_failed=pages_failed,
                total_results=total_results,
                unique_products=unique_products,
                duplicates=duplicates,
                skipped=skipped,
                stop_reason=stop_reason,
                complete=complete,
                snapshot_path=final_snapshot,
                metadata_path=final_meta,
            )

            tmp_meta.write_text(
                json.dumps(result.to_metadata_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            _publish_pair_without_overwrite(tmp_snapshot, final_snapshot, tmp_meta, final_meta)
            return result
        except BaseException:
            tmp_snapshot.unlink(missing_ok=True)
            tmp_meta.unlink(missing_ok=True)
            raise


def format_zh_summary(result: CatalogRunResult) -> str:
    status_label = "完整" if result.complete else "不完整"
    expected_text = str(result.pages_expected) if result.pages_expected is not None else "未知"
    total_text = str(result.total_results) if result.total_results is not None else "未知"
    lines = [
        f"全目錄抓取結果：{status_label}（run_id: {result.run_id}）",
        (
            f"頁數：成功 {result.pages_fetched} / 預期 {expected_text}，"
            f"失敗 {len(result.pages_failed)} 頁，請求 {result.request_count} 次"
        ),
        (
            f"商品：不重複 {result.unique_products} / 總數 {total_text}，"
            f"重複 {result.duplicates}，略過 {result.skipped}"
        ),
        f"停止原因：{result.stop_reason}",
        f"輸出檔案：{result.snapshot_path}",
    ]
    return "\n".join(lines)
