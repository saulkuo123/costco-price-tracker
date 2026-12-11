from __future__ import annotations

import errno
import gzip
import json
import math
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import requests

CATALOG_ENDPOINT = "https://www.costco.com.tw/rest/v2/taiwan/products/search"
CATALOG_HOST = "www.costco.com.tw"
CATALOG_BASE_URL = "https://www.costco.com.tw"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
TAIPEI_TZ = ZoneInfo("Asia/Taipei")

MIN_DELAY_SECONDS = 1.5
DEFAULT_MAX_REQUESTS = 150
DEFAULT_PAGE_SIZE = 100
DEFAULT_TIMEOUT = 20.0
MAX_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 60.0
MAX_CONSECUTIVE_FAILURES = 5
MAX_RECORDED_PRODUCT_ERRORS = 10
OUTPUT_FILE_MODE = 0o644

_SORT_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_HOST_LABEL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")

_NON_RETRYABLE_REQUEST_ERRORS = (
    requests.TooManyRedirects,
    requests.URLRequired,
    requests.exceptions.MissingSchema,
    requests.exceptions.InvalidSchema,
    requests.exceptions.InvalidURL,
    requests.exceptions.InvalidHeader,
    requests.exceptions.InvalidProxyURL,
)

_HARDLINK_UNSUPPORTED_ERRNOS = frozenset(
    code
    for name in ("EOPNOTSUPP", "ENOTSUP", "EPERM", "ENOSYS", "EXDEV", "EINVAL")
    if (code := getattr(errno, name, None)) is not None
)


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
    total_results_min: int | None = None
    total_results_max: int | None = None
    totals_decreased: bool = False
    short_pages: list[dict[str, Any]] = field(default_factory=list)
    product_error_count: int = 0
    product_errors: list[dict[str, Any]] = field(default_factory=list)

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
            "short_pages": list(self.short_pages),
            "total_results": self.total_results,
            "total_results_min": self.total_results_min,
            "total_results_max": self.total_results_max,
            "totals_decreased": self.totals_decreased,
            "unique_products": self.unique_products,
            "duplicates": self.duplicates,
            "skipped": self.skipped,
            "product_error_count": self.product_error_count,
            "product_errors": list(self.product_errors),
            "stop_reason": self.stop_reason,
            "complete": self.complete,
            "snapshot_file": self.snapshot_path.name,
        }


def _has_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _sanitize_error_text(text: str) -> str:
    return text.encode("utf-8", errors="backslashreplace").decode("utf-8")


def _has_disallowed_url_chars(text: str) -> bool:
    return any(
        ch == "\\"
        or ch.isspace()
        or ord(ch) < 32
        or ord(ch) == 127
        or (0xD800 <= ord(ch) <= 0xDFFF)
        for ch in text
    )


def _is_costco_tw_host(host: str) -> bool:
    lowered = host.lower()
    if lowered == "costco.com.tw":
        return True
    suffix = ".costco.com.tw"
    if not lowered.endswith(suffix):
        return False
    prefix = lowered[: -len(suffix)]
    if not prefix:
        return False
    return all(_HOST_LABEL_PATTERN.match(label) is not None for label in prefix.split("."))


def validate_catalog_url(url: str) -> None:
    if not isinstance(url, str) or not url or _has_disallowed_url_chars(url):
        raise ValueError(f"catalog crawler received invalid URL: {url!r}")
    try:
        parsed = urlparse(url)
        _ = parsed.hostname
    except ValueError as exc:
        raise ValueError(f"catalog crawler received malformed URL {url!r}: {exc}") from exc
    if parsed.scheme.lower() != "https":
        raise ValueError(f"catalog crawler requires https URL, got: {url!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"catalog crawler forbids userinfo in URL: {url!r}")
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
    if not isinstance(value, str) or _has_surrogate(value):
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            result = float(value)
        except (OverflowError, ValueError, TypeError):
            return None
        return result if math.isfinite(result) else None
    return None


def _as_nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _as_pos_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 1:
        return value
    return None


def _as_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _normalize_costco_tw_https_url(raw_url: Any) -> str | None:
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned or _has_disallowed_url_chars(cleaned):
        return None
    lower = cleaned.lower()
    if not (cleaned.startswith("/") or lower.startswith("https://")):
        return None
    try:
        candidate = urljoin(CATALOG_BASE_URL, cleaned)
        parsed = urlparse(candidate)
        host = parsed.hostname
    except ValueError:
        return None
    if _has_disallowed_url_chars(candidate):
        return None
    if parsed.scheme.lower() != "https":
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if not host or not _is_costco_tw_host(host):
        return None
    return candidate


def parse_product_url(raw_url: Any) -> str | None:
    return _normalize_costco_tw_https_url(raw_url)


def extract_category_path(product_url: str | None) -> list[str]:
    if not product_url:
        return []
    try:
        parsed = urlparse(product_url)
    except ValueError:
        return []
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
    return _normalize_costco_tw_https_url(raw_url)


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
    if not isinstance(raw_value, str) or _has_surrogate(raw_value):
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            return None
        return dt.astimezone(TAIPEI_TZ).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        return None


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
            if dt is None:
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0.0, (dt.astimezone(timezone.utc) - now_utc).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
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
    if isinstance(raw_code, str):
        if _has_surrogate(raw_code):
            return None
        code = raw_code.strip()
    elif isinstance(raw_code, int):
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


def _total_results_fell(largest_seen: int, reported: int) -> bool:
    return reported * 100 < largest_seen * 99


def _total_pages_fell(largest_seen: int, reported: int) -> bool:
    return (largest_seen - reported > 1) and (reported * 100 < largest_seen * 99)


def _compute_complete(
    *,
    stop_reason: str,
    pages_expected: int | None,
    pages_fetched: int,
    pages_failed: list[dict[str, Any]],
    total_results: int | None,
    unique_products: int,
    totals_decreased: bool = False,
    product_error_count: int = 0,
    short_pages: list[dict[str, Any]] | None = None,
) -> bool:
    if stop_reason != "completed":
        return False
    if totals_decreased:
        return False
    if short_pages:
        return False
    if product_error_count > 0:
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


def _publish_file_without_overwrite(tmp_path: Path, final_path: Path) -> None:
    os.chmod(tmp_path, OUTPUT_FILE_MODE)
    try:
        os.link(tmp_path, final_path)
        return
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _HARDLINK_UNSUPPORTED_ERRNOS:
            raise

    # Fallback for filesystems that do not support hard links (e.g. FAT/exFAT/FUSE):
    # O_CREAT | O_EXCL atomically refuses to overwrite an existing file.
    fd = os.open(final_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OUTPUT_FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as dst_fh, tmp_path.open("rb") as src_fh:
            shutil.copyfileobj(src_fh, dst_fh)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.chmod(final_path, OUTPUT_FILE_MODE)
    except BaseException:
        final_path.unlink(missing_ok=True)
        raise


def _publish_pair_without_overwrite(
    tmp_snapshot: Path,
    final_snapshot: Path,
    tmp_meta: Path,
    final_meta: Path,
) -> None:
    published_snapshot = False
    try:
        # Publish the snapshot first and run.json LAST so run.json is the marker of a finished run.
        _publish_file_without_overwrite(tmp_snapshot, final_snapshot)
        published_snapshot = True
        _publish_file_without_overwrite(tmp_meta, final_meta)
    except BaseException:
        if published_snapshot:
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
            sess.trust_env = False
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
        short_pages: list[dict[str, Any]] = []
        total_results: int | None = None
        total_results_min: int | None = None
        total_results_max: int | None = None
        totals_decreased = False
        unique_products = 0
        duplicates = 0
        skipped = 0
        product_error_count = 0
        product_errors: list[dict[str, Any]] = []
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

        def schedule_backoff(attempt_idx: int) -> None:
            nonlocal next_allowed_start
            backoff = delay * (2 ** (attempt_idx + 1))
            next_allowed_start = max(
                (last_request_start or 0.0) + delay,
                self.clock() + backoff,
            )

        try:
            with gzip.open(tmp_snapshot, mode="wb") as gz_handle:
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
                    is_short_page = False
                    short_fallback_failed = False
                    best_short_payload: dict[str, Any] | None = None
                    last_attempt_was_short = False

                    for attempt in range(MAX_ATTEMPTS):
                        if request_count >= req_cap:
                            abort_reason = "max_requests_reached"
                            if last_attempt_was_short and best_short_payload is not None:
                                payload = best_short_payload
                                is_short_page = True
                                page_error = None
                            elif page_error:
                                page_error = (
                                    f"{page_error} (stopped: max_requests={req_cap} reached)"
                                )
                            else:
                                page_error = f"stopped: max_requests={req_cap} reached"
                            break

                        wait_for_slot()
                        request_count += 1
                        last_attempt_was_short = False

                        try:
                            resp = self.session.get(
                                self.endpoint,
                                params=params,
                                timeout=self.timeout,
                                allow_redirects=False,
                            )
                        except _NON_RETRYABLE_REQUEST_ERRORS as exc:
                            page_error = _sanitize_error_text(f"{type(exc).__name__}: {exc}")
                            break
                        except requests.RequestException as exc:
                            page_error = _sanitize_error_text(f"{type(exc).__name__}: {exc}")
                            if attempt + 1 < MAX_ATTEMPTS:
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{page_error} (after {MAX_ATTEMPTS} attempts)"
                            break
                        except ValueError as exc:
                            # requests may raise bare ValueError on malformed redirect Location
                            # even when allow_redirects=False; keep handler tight around session.get.
                            page_error = _sanitize_error_text(f"malformed response/redirect: {exc}")
                            break

                        if _response_is_redirect(resp):
                            location = _header_get(getattr(resp, "headers", None), "Location")
                            suffix = f" -> {location}" if location else ""
                            page_error = _sanitize_error_text(
                                f"redirect refused (HTTP {resp.status_code}{suffix})"
                            )
                            break

                        resp_url = getattr(resp, "url", None)
                        if isinstance(resp_url, str) and resp_url.strip():
                            try:
                                validate_catalog_url(resp_url)
                            except ValueError as exc:
                                page_error = _sanitize_error_text(f"disallowed response URL: {exc}")
                                break

                        status = resp.status_code
                        if status == 403:
                            page_error = "HTTP 403 Forbidden"
                            abort_reason = "http_403"
                            break

                        if status in (429, 503):
                            now_utc = _to_taipei(self.now_fn()).astimezone(timezone.utc)
                            raw_retry = _header_get(getattr(resp, "headers", None), "Retry-After")
                            retry_after = parse_retry_after(raw_retry, now_utc)
                            if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
                                page_error = (
                                    f"HTTP {status} Retry-After {retry_after:g}s exceeds "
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
                            label = (
                                "HTTP 429 Too Many Requests"
                                if status == 429
                                else "HTTP 503 Service Unavailable"
                            )
                            page_error = label
                            if attempt + 1 < MAX_ATTEMPTS:
                                continue
                            page_error = f"{label} (after {MAX_ATTEMPTS} attempts)"
                            break

                        if 500 <= status < 600:
                            page_error = f"HTTP {status}"
                            if attempt + 1 < MAX_ATTEMPTS:
                                schedule_backoff(attempt)
                                continue
                            page_error = f"HTTP {status} (after {MAX_ATTEMPTS} attempts)"
                            break

                        if status != 200:
                            page_error = f"HTTP {status}"
                            break

                        try:
                            parsed_json = resp.json()
                        except (ValueError, json.JSONDecodeError) as exc:
                            err = _sanitize_error_text(f"invalid JSON: {exc}")
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = err
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{err} (after {MAX_ATTEMPTS} attempts)"
                            break

                        if not isinstance(parsed_json, dict) or not isinstance(
                            parsed_json.get("products"), list
                        ):
                            err = "invalid JSON payload structure (missing products list)"
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = err
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{err} (after {MAX_ATTEMPTS} attempts)"
                            break

                        pagination = parsed_json.get("pagination")
                        if not isinstance(pagination, dict):
                            err = "invalid pagination (missing pagination object)"
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = err
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{err} (after {MAX_ATTEMPTS} attempts)"
                            break
                        new_total_pages = _as_pos_int(pagination.get("totalPages"))
                        new_total_results = _as_pos_int(pagination.get("totalResults"))
                        if new_total_pages is None or new_total_results is None:
                            err = (
                                "invalid pagination (totalPages and totalResults must be positive integers)"
                            )
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = err
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{err} (after {MAX_ATTEMPTS} attempts)"
                            break

                        expected_total_pages = (new_total_results + per_page - 1) // per_page
                        if new_total_pages != expected_total_pages:
                            err = (
                                f"invalid pagination (totalPages={new_total_pages} does not match "
                                f"expected {expected_total_pages} for totalResults={new_total_results}, "
                                f"page_size={per_page})"
                            )
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = err
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{err} (after {MAX_ATTEMPTS} attempts)"
                            break

                        raw_products = parsed_json["products"]
                        required_products = max(
                            0, min(per_page, new_total_results - current_page * per_page)
                        )
                        if required_products == 0 and not raw_products:
                            payload = parsed_json
                            page_error = None
                            break

                        if required_products > 0 and not raw_products:
                            err = "empty products list"
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = err
                                schedule_backoff(attempt)
                                continue
                            page_error = f"{err} (after {MAX_ATTEMPTS} attempts)"
                            break

                        if len(raw_products) < required_products:
                            if best_short_payload is None or len(raw_products) >= len(
                                best_short_payload["products"]
                            ):
                                best_short_payload = parsed_json
                            last_attempt_was_short = True
                            if attempt + 1 < MAX_ATTEMPTS:
                                page_error = (
                                    f"short page ({len(raw_products)}/{required_products} products)"
                                )
                                schedule_backoff(attempt)
                                continue
                            payload = best_short_payload
                            is_short_page = True
                            page_error = None
                            break

                        payload = parsed_json
                        page_error = None
                        break

                    if payload is None and best_short_payload is not None:
                        payload = best_short_payload
                        is_short_page = True
                        short_fallback_failed = True

                    if payload is not None:
                        pagination = payload["pagination"]
                        new_total_pages = pagination["totalPages"]
                        new_total_results = pagination["totalResults"]

                        if pages_expected is None:
                            pages_expected = new_total_pages
                        elif new_total_pages > pages_expected:
                            pages_expected = new_total_pages
                        elif _total_pages_fell(pages_expected, new_total_pages):
                            totals_decreased = True

                        if total_results_min is None or new_total_results < total_results_min:
                            total_results_min = new_total_results
                        if total_results_max is None or new_total_results > total_results_max:
                            total_results_max = new_total_results

                        if total_results is None:
                            total_results = new_total_results
                        elif new_total_results > total_results:
                            total_results = new_total_results
                        elif _total_results_fell(total_results, new_total_results):
                            totals_decreased = True

                        raw_products = payload["products"]
                        if is_short_page:
                            short_pages.append(
                                {"page": current_page, "product_count": len(raw_products)}
                            )

                        required_products = max(
                            0, min(per_page, new_total_results - current_page * per_page)
                        )
                        if required_products == 0 and not raw_products:
                            consecutive_failures = 0
                            pages_fetched += 1
                            if abort_reason is not None:
                                stop_reason = abort_reason
                                break
                            current_page += 1
                            continue

                        page_new = 0
                        page_dups = 0
                        page_skipped = 0

                        for item in raw_products:
                            try:
                                record = parse_catalog_product(item)
                                if record is None:
                                    skipped += 1
                                    page_skipped += 1
                                    continue
                                code = record["code"]
                                if code in seen_codes:
                                    duplicates += 1
                                    page_dups += 1
                                    continue
                                encoded_line = (
                                    json.dumps(record, ensure_ascii=False) + "\n"
                                ).encode("utf-8")
                            except Exception as exc:
                                skipped += 1
                                page_skipped += 1
                                product_error_count += 1
                                if len(product_errors) < MAX_RECORDED_PRODUCT_ERRORS:
                                    raw_code = item.get("code") if isinstance(item, dict) else None
                                    safe_code = (
                                        _sanitize_error_text(str(raw_code))
                                        if raw_code is not None
                                        else None
                                    )
                                    product_errors.append(
                                        {
                                            "page": current_page,
                                            "code": safe_code,
                                            "error": _sanitize_error_text(
                                                f"{type(exc).__name__}: {exc}"
                                            ),
                                        }
                                    )
                                continue

                            gz_handle.write(encoded_line)
                            seen_codes.add(code)
                            unique_products += 1
                            page_new += 1

                        if not short_fallback_failed:
                            if page_new > 0:
                                pages_fetched += 1
                                if is_short_page:
                                    consecutive_failures += 1
                                    if abort_reason is not None:
                                        stop_reason = abort_reason
                                        break
                                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                                        stop_reason = "consecutive_failures"
                                        break
                                else:
                                    consecutive_failures = 0
                                    if abort_reason is not None:
                                        stop_reason = abort_reason
                                        break
                                current_page += 1
                                continue

                            if not raw_products:
                                page_error = "empty products list"
                            else:
                                page_error = (
                                    f"no new valid products "
                                    f"(duplicates={page_dups}, skipped={page_skipped})"
                                )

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
                totals_decreased=totals_decreased,
                product_error_count=product_error_count,
                short_pages=short_pages,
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
                short_pages=short_pages,
                total_results=total_results,
                total_results_min=total_results_min,
                total_results_max=total_results_max,
                totals_decreased=totals_decreased,
                unique_products=unique_products,
                duplicates=duplicates,
                skipped=skipped,
                product_error_count=product_error_count,
                product_errors=product_errors,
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
    ]
    if not result.complete:
        reasons: list[str] = []
        if result.stop_reason != "completed":
            reasons.append(f"提前停止（{result.stop_reason}）")
        if result.totals_decreased:
            if (
                result.total_results_min is not None
                and result.total_results_max is not None
                and result.total_results_min < result.total_results_max
            ):
                reasons.append(
                    f"總數下降（最低 {result.total_results_min} / 最高 {result.total_results_max}）"
                )
            else:
                reasons.append("總數下降")
        if result.short_pages:
            reasons.append(f"短頁 {len(result.short_pages)} 頁")
        if result.product_error_count > 0:
            reasons.append(f"商品錯誤 {result.product_error_count} 筆")
        if result.pages_failed:
            reasons.append(f"頁面失敗 {len(result.pages_failed)} 頁")
        if result.pages_expected is None or result.pages_expected <= 0:
            reasons.append("缺少預期總頁數")
        elif result.pages_fetched < result.pages_expected:
            reasons.append(f"抓取頁數不足（{result.pages_fetched}/{result.pages_expected}）")
        if result.total_results is None or result.total_results <= 0:
            reasons.append("缺少商品總數")
        elif result.unique_products * 100 < result.total_results * 99:
            reasons.append(f"商品數未達 99%（{result.unique_products}/{result.total_results}）")
        reason_text = "、".join(reasons) if reasons else "未知"
        lines.append(f"不完整原因：{reason_text}")
    lines.append(f"輸出檔案：{result.snapshot_path}")
    return "\n".join(lines)
