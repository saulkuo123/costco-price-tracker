from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from .crawler import CostcoCrawler
from .storage import SQLiteStore

STAMP_RE = re.compile(r"(?P<d>\d{8})_(?P<t>\d{6})")
TW_ZONE = ZoneInfo("Asia/Taipei")


def backfill_from_raw(
    store: SQLiteStore,
    crawler: CostcoCrawler,
    raw_path: str | Path,
    start_date: date,
    end_date: date,
    max_files: int = 5000,
    max_file_size_bytes: int = 5_000_000,
) -> dict[str, Any]:
    root = Path(raw_path)
    files = sorted(root.rglob("*.json"))[:max_files]
    files_used = 0
    skipped_large_files = 0
    total_products = 0
    total_fetched = 0
    total_new = 0
    total_updated = 0
    total_prices = 0
    by_date: dict[str, dict[str, int]] = {}

    for file in files:
        try:
            if file.stat().st_size > max_file_size_bytes:
                skipped_large_files += 1
                continue
        except OSError:
            continue
        try:
            doc = json.loads(file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        ts = _guess_crawled_at(file, doc)
        if ts is None:
            continue
        d = ts.date()
        if d < start_date or d > end_date:
            continue

        payload = doc.get("payload") if isinstance(doc, dict) else None
        params = doc.get("params") if isinstance(doc, dict) else None
        products = payload.get("products") if isinstance(payload, dict) else None
        if not isinstance(products, list):
            continue

        category_fallback = _extract_category_fallback(params if isinstance(params, dict) else {})
        snaps = []
        for product in products:
            if not isinstance(product, dict):
                continue
            snap = crawler._extract_tw_product(
                product=product,
                category_url="https://www.costco.com.tw",
                crawled_at=ts,
                category_fallback=category_fallback,
            )
            if snap:
                snaps.append(snap)

        if not snaps:
            continue

        files_used += 1
        total_products += len(products)
        total_fetched += len(snaps)
        save = store.save_snapshots(snaps)
        total_new += save.inserted_products
        total_updated += save.updated_products
        total_prices += save.inserted_prices

        key = d.isoformat()
        entry = by_date.setdefault(
            key,
            {"files": 0, "fetched": 0, "new": 0, "updated": 0, "price_rows": 0},
        )
        entry["files"] += 1
        entry["fetched"] += len(snaps)
        entry["new"] += save.inserted_products
        entry["updated"] += save.updated_products
        entry["price_rows"] += save.inserted_prices

    return {
        "raw_path": str(root),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "files_scanned": len(files),
        "skipped_large_files": skipped_large_files,
        "files_used": files_used,
        "products_in_payload": total_products,
        "snapshots_parsed": total_fetched,
        "new_products": total_new,
        "updated_products": total_updated,
        "inserted_price_rows": total_prices,
        "by_date": by_date,
    }


def backfill_missing_dates(
    store: SQLiteStore,
    crawler: CostcoCrawler,
    raw_path: str | Path,
    days: int = 30,
) -> dict[str, Any]:
    missing = store.get_missing_price_dates(days=days)
    reports: list[dict] = []
    for missing_date in missing:
        d = date.fromisoformat(missing_date)
        reports.append(backfill_from_raw(store, crawler, raw_path, d, d))
    return {
        "days": days,
        "missing_dates": missing,
        "runs": reports,
    }


def _guess_crawled_at(file: Path, doc: dict[str, Any]) -> datetime | None:
    fetched_at = doc.get("fetched_at")
    if isinstance(fetched_at, str) and fetched_at.strip():
        parsed = _parse_datetime(fetched_at)
        if parsed:
            return parsed

    for parent in [file.parent.name, file.parent.parent.name]:
        m = STAMP_RE.search(parent)
        if not m:
            continue
        dt_text = f"{m.group('d')}{m.group('t')}"
        try:
            return datetime.strptime(dt_text, "%Y%m%d%H%M%S")
        except ValueError:
            continue
    return None


def _parse_datetime(text: str) -> datetime | None:
    raw = text.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo:
        return dt.astimezone(TW_ZONE).replace(tzinfo=None)
    return dt


def _extract_category_fallback(params: dict[str, Any]) -> str | None:
    category = params.get("category")
    if category:
        return str(category)
    query = params.get("query")
    if isinstance(query, str):
        q = unquote(query)
        marker = ":category:"
        if marker in q:
            return q.split(marker, 1)[1].strip() or None
    return None
