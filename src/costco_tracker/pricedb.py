"""Rebuildable price history from crawl-all snapshot pairs."""

from __future__ import annotations

import gzip
import json
import math
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import zlib
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_DB = "data/prices.db"
DEFAULT_SNAPSHOTS = "data/snapshots"
TAIPEI = ZoneInfo("Asia/Taipei")
SCHEMA_VERSION = 2
APPLICATION_ID = 0x43505450  # CPTP
_SIDECARS = ("-journal", "-wal", "-shm")
_SAMPLE_LIMIT = 5
EVENT_TYPES = (
    "price_drop", "price_rise", "out_of_stock", "restocked",
    "new_arrival", "disappeared", "reappeared",
)

_PRODUCT_FIELDS = (
    "name", "english_name", "url", "image_url", "category_path", "unit_type", "currency",
    "warehouse_pickup_only", "warehouse_fulfilled", "available_for_pickup",
    "is_base_product", "max_order_quantity",
)
_HISTORY_FIELDS = {
    "price_history": (
        "price", "base_price", "discount_amount", "promo_start", "promo_end",
        "price_per_unit", "hide_price", "promo_start_date", "promo_end_date",
    ),
    "stock_history": ("stock_status", "purchasable"),
    "rating_history": ("average_rating", "review_count"),
}

_SCHEMA = """
CREATE TABLE runs (
    run_no INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    crawl_date TEXT NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    total_results INTEGER,
    unique_products INTEGER NOT NULL,
    stop_reason TEXT NOT NULL,
    absence_usable INTEGER NOT NULL DEFAULT 0 CHECK (absence_usable IN (0, 1)),
    absence_reason TEXT,
    previous_absence_unique_products INTEGER,
    listed_products INTEGER,
    newly_missing_products INTEGER,
    invalid_products INTEGER NOT NULL,
    invalid_fields INTEGER NOT NULL
);
CREATE TABLE products (
    code TEXT PRIMARY KEY NOT NULL,
    name TEXT,
    english_name TEXT,
    url TEXT,
    image_url TEXT,
    category_path TEXT,
    unit_type TEXT,
    currency TEXT,
    warehouse_pickup_only INTEGER,
    warehouse_fulfilled INTEGER,
    available_for_pickup INTEGER,
    is_base_product INTEGER,
    max_order_quantity INTEGER,
    first_seen_run INTEGER NOT NULL REFERENCES runs,
    last_seen_run INTEGER NOT NULL REFERENCES runs,
    listed INTEGER NOT NULL DEFAULT 1 CHECK (listed IN (0, 1)),
    missing_since_date TEXT
) WITHOUT ROWID;
CREATE TABLE price_history (
    code TEXT NOT NULL REFERENCES products,
    from_run INTEGER NOT NULL REFERENCES runs,
    to_run INTEGER NOT NULL REFERENCES runs CHECK (to_run >= from_run),
    price REAL,
    base_price REAL,
    discount_amount REAL,
    promo_start TEXT,
    promo_end TEXT,
    price_per_unit REAL,
    hide_price INTEGER,
    promo_start_date TEXT,
    promo_end_date TEXT,
    PRIMARY KEY (code, from_run)
) WITHOUT ROWID;
CREATE TABLE stock_history (
    code TEXT NOT NULL REFERENCES products,
    from_run INTEGER NOT NULL REFERENCES runs,
    to_run INTEGER NOT NULL REFERENCES runs CHECK (to_run >= from_run),
    stock_status TEXT,
    purchasable INTEGER,
    PRIMARY KEY (code, from_run)
) WITHOUT ROWID;
CREATE TABLE rating_history (
    code TEXT NOT NULL REFERENCES products,
    from_run INTEGER NOT NULL REFERENCES runs,
    to_run INTEGER NOT NULL REFERENCES runs CHECK (to_run >= from_run),
    average_rating REAL,
    review_count INTEGER,
    PRIMARY KEY (code, from_run)
) WITHOUT ROWID;
CREATE TABLE events (
    run_no INTEGER NOT NULL REFERENCES runs,
    code TEXT NOT NULL REFERENCES products,
    type TEXT NOT NULL,
    old_value,
    new_value,
    last_seen_run INTEGER REFERENCES runs,
    PRIMARY KEY (run_no, code, type)
) WITHOUT ROWID;
CREATE INDEX runs_by_date ON runs (crawl_date, run_no);
CREATE INDEX absence_baselines ON runs (run_no) WHERE absence_usable = 1;
CREATE INDEX events_by_type ON events (type, run_no);
CREATE INDEX observed_prices ON price_history (code, price, from_run) WHERE price IS NOT NULL;
CREATE INDEX promotions_by_end ON price_history (promo_end_date) WHERE promo_end_date IS NOT NULL;
"""

_PRODUCT_UPSERT = f"""
    INSERT INTO products (code, {", ".join(_PRODUCT_FIELDS)}, first_seen_run, last_seen_run)
    VALUES ({", ".join("?" for _ in range(len(_PRODUCT_FIELDS) + 3))})
    ON CONFLICT (code) DO UPDATE SET
        {", ".join(f"{name} = excluded.{name}" for name in _PRODUCT_FIELDS)},
        last_seen_run = excluded.last_seen_run, listed = 1, missing_since_date = NULL
"""


class PriceDBError(ValueError):
    """A database operation could not safely be completed."""


class SnapshotError(ValueError):
    """A snapshot pair is missing or invalid."""


@dataclass(frozen=True)
class _Run:
    run_id: str
    started_at: str
    finished_at: str
    started_at_utc: str
    crawl_date: str
    complete: bool
    total_results: int | None
    unique_products: int
    stop_reason: str


@dataclass
class IngestResult:
    ingested: int = 0
    unchanged: int = 0
    skipped: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    invalid_products: int = 0
    invalid_fields: int = 0


class RebuildBlocked(PriceDBError):
    """Skipped or refused runs prevented publishing a rebuild."""

    def __init__(self, result: IngestResult) -> None:
        self.result = result
        super().__init__("\n".join(result.skipped + result.refused))


@dataclass
class _Batch:
    records: list[dict[str, Any]] = field(default_factory=list)
    invalid_products: int = 0
    invalid_fields: int = 0
    invalid_samples: list[str] = field(default_factory=list)


def _connect(path: Path, *, mode: str = "rwc") -> sqlite3.Connection:
    target = f"{path.resolve().as_uri()}?mode={mode}"
    conn = sqlite3.connect(target, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _check_schema(conn: sqlite3.Connection, *, initialize: bool = False) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    app_id = conn.execute("PRAGMA application_id").fetchone()[0]
    if version == SCHEMA_VERSION and app_id == APPLICATION_ID:
        return
    if app_id == APPLICATION_ID:
        raise PriceDBError(f"價格資料庫 schema 版本為 {version}，請執行 db-rebuild 重建。")
    if (
        initialize and version == 0 and app_id == 0
        and not conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
    ):
        conn.executescript(f"""
            BEGIN IMMEDIATE;
            {_SCHEMA}
            PRAGMA application_id = {APPLICATION_ID};
            PRAGMA user_version = {SCHEMA_VERSION};
            COMMIT;
        """)
        return
    raise PriceDBError(f"無法使用此價格資料庫（schema 版本 {version} 或識別碼不符）。")


def _text(value: Any) -> bool:
    return isinstance(value, str) and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _count(value: Any) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _number(value: Any) -> bool:
    if type(value) is int:
        return -(2**63) <= value < 2**63
    return type(value) is float and math.isfinite(value)


def _timestamp(value: Any) -> datetime:
    if not _text(value):
        raise ValueError("必須為含時區的 ISO 日期時間")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("必須為含時區的 ISO 日期時間")
    return parsed


def _read_run(folder: Path, run_id: str) -> _Run:
    if not _text(run_id) or not run_id:
        raise SnapshotError("檔名缺少有效的 run_id")
    path = folder / f"{run_id}.run.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise SnapshotError(f"無法讀取 {path.name}（{exc}）") from exc
    if not isinstance(meta, dict):
        raise SnapshotError(".run.json 必須為 JSON 物件")
    required = ("run_id", "started_at", "finished_at", "complete", "total_results",
                "unique_products", "stop_reason")
    missing = [key for key in required if key not in meta]
    if missing:
        raise SnapshotError(f".run.json 缺少欄位 {', '.join(missing)}")
    if meta["run_id"] != run_id or meta.get("snapshot_file", f"{run_id}.jsonl.gz") != f"{run_id}.jsonl.gz":
        raise SnapshotError(".run.json 與快照檔名不符")
    if type(meta["complete"]) is not bool:
        raise SnapshotError("complete 必須為布林值")
    if not _count(meta["unique_products"]):
        raise SnapshotError("unique_products 必須為非負整數")
    if meta["total_results"] is not None and not _count(meta["total_results"]):
        raise SnapshotError("total_results 必須為非負整數或 null")
    if not _text(meta["stop_reason"]) or not meta["stop_reason"]:
        raise SnapshotError("stop_reason 必須為非空字串")
    try:
        started = _timestamp(meta["started_at"])
        finished = _timestamp(meta["finished_at"])
        started_utc = started.astimezone(timezone.utc).isoformat(timespec="microseconds")
        crawl_date = started.astimezone(TAIPEI).date().isoformat()
        if finished < started:
            raise ValueError("finished_at 早於 started_at")
    except (ValueError, OverflowError) as exc:
        raise SnapshotError(f"無效的抓取時間（{exc}）") from exc
    return _Run(
        run_id, meta["started_at"], meta["finished_at"], started_utc, crawl_date,
        meta["complete"], meta["total_results"], meta["unique_products"], meta["stop_reason"],
    )


def _snapshot_runs(folder: Path, result: IngestResult) -> list[_Run]:
    # The crawler writes metadata last. A gzip alone may be an active crawl.
    run_ids = [
        path.name.removesuffix(".run.json") for path in folder.iterdir()
        if not path.name.startswith(".") and path.name.endswith(".run.json")
    ]
    runs = []
    for run_id in sorted(run_ids):
        try:
            runs.append(_read_run(folder, run_id))
        except FileNotFoundError:
            continue
        except SnapshotError as exc:
            result.skipped.append(f"略過 {run_id}：{exc}")
    return sorted(runs, key=lambda run: (run.started_at_utc, run.run_id))


_TEXT_FIELDS = (
    "name", "english_name", "url", "image_url", "unit_type", "currency", "stock_status",
)
_BOOL_FIELDS = (
    "warehouse_pickup_only", "warehouse_fulfilled", "available_for_pickup",
    "is_base_product", "purchasable", "hide_price",
)
_NUMBER_FIELDS = ("price", "base_price", "discount_amount", "price_per_unit", "average_rating")
_POSITIVE_PRICE_FIELDS = {"price", "base_price", "price_per_unit"}
_COUNT_FIELDS = ("max_order_quantity", "review_count")


def _read_product(line: str) -> tuple[dict[str, Any], list[str]]:
    record = json.loads(line)
    if not isinstance(record, dict) or not _text(record.get("code")) or not record["code"].strip():
        raise ValueError("商品必須有非空的 code 字串")
    invalid = []
    for fields, valid in (
        (_TEXT_FIELDS, _text), (_BOOL_FIELDS, lambda value: type(value) is bool),
        (_NUMBER_FIELDS, _number), (_COUNT_FIELDS, _count),
    ):
        for key in fields:
            value = record.get(key)
            if value is not None and (not valid(value) or (key in _POSITIVE_PRICE_FIELDS and value <= 0)):
                invalid.append(key)
                record[key] = None
    category = record.get("category_path")
    if category is not None:
        if not isinstance(category, list) or not all(map(_text, category)):
            invalid.append("category_path")
            record["category_path"] = None
        else:
            record["category_path"] = json.dumps(category, ensure_ascii=False, separators=(",", ":"))
    for key in _NUMBER_FIELDS:
        if record.get(key) is not None:
            record[key] = float(record[key])
    for key in ("promo_start", "promo_end"):
        value = record.get(key)
        if value is not None:
            try:
                record[f"{key}_date"] = _timestamp(value).astimezone(TAIPEI).date().isoformat()
            except (ValueError, OverflowError):
                invalid.append(key)
                record[key] = None
    return record, invalid


def _read_products(folder: Path, run: _Run) -> _Batch:
    path = folder / f"{run.run_id}.jsonl.gz"
    batch = _Batch()
    codes = set()
    try:
        if path.stat().st_size == 0:
            raise SnapshotError(".jsonl.gz 快照為空檔案")
        with gzip.open(path, "rt", encoding="utf-8") as source:
            for line_no, line in enumerate(source, start=1):
                try:
                    record, invalid = _read_product(line)
                    code = record["code"]
                    if code in codes:
                        raise ValueError(f"重複商品 code {code}")
                except (ValueError, OverflowError, RecursionError) as exc:
                    raise SnapshotError(f"快照第 {line_no} 行無效（{exc}）") from exc
                codes.add(code)
                batch.records.append(record)
                if invalid:
                    batch.invalid_products += 1
                    batch.invalid_fields += len(invalid)
                    if len(batch.invalid_samples) < _SAMPLE_LIMIT:
                        batch.invalid_samples.append(f"第 {line_no} 行（{'、'.join(invalid)}）")
    except FileNotFoundError as exc:
        raise SnapshotError("缺少 .jsonl.gz 快照") from exc
    except (OSError, EOFError, UnicodeError, zlib.error) as exc:
        raise SnapshotError(f"無法讀取 .jsonl.gz 快照（{exc}）") from exc
    if len(batch.records) != run.unique_products:
        raise SnapshotError(
            f"快照有 {len(batch.records)} 行，unique_products 為 {run.unique_products}"
        )
    return batch


def _record_state(
    conn: sqlite3.Connection, table: str, code: str, run_no: int, record: dict[str, Any],
    *, reappeared: bool,
) -> sqlite3.Row | None:
    fields = _HISTORY_FIELDS[table]
    values = tuple(record.get(field) for field in fields)
    old_row = conn.execute(
        f"SELECT from_run, {', '.join(fields)} FROM {table} "
        "WHERE code = ? ORDER BY from_run DESC LIMIT 1", (code,),
    ).fetchone()
    if old_row is not None and not reappeared and tuple(old_row)[1:] == values:
        conn.execute(
            f"UPDATE {table} SET to_run = ? WHERE code = ? AND from_run = ?",
            (run_no, code, old_row["from_run"]),
        )
    else:
        placeholders = ", ".join("?" for _ in range(len(fields) + 3))
        conn.execute(
            f"INSERT INTO {table} (code, from_run, to_run, {', '.join(fields)}) "
            f"VALUES ({placeholders})",
            (code, run_no, run_no, *values),
        )
    return old_row


def _add_event(
    conn: sqlite3.Connection, run_no: int, code: str, event_type: str,
    old: float | str | None = None, new: float | str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (run_no, code, type, old_value, new_value) VALUES (?, ?, ?, ?, ?)",
        (run_no, code, event_type, old, new),
    )


def _record_product(
    conn: sqlite3.Connection, run_no: int, record: dict[str, Any], had_complete_run: bool,
) -> None:
    code = record["code"]
    old_product = conn.execute("SELECT listed FROM products WHERE code = ?", (code,)).fetchone()
    reappeared = old_product is not None and not old_product["listed"]
    conn.execute(
        _PRODUCT_UPSERT, (code, *(record.get(key) for key in _PRODUCT_FIELDS), run_no, run_no),
    )
    old_price = _record_state(conn, "price_history", code, run_no, record, reappeared=reappeared)
    old_stock = _record_state(conn, "stock_history", code, run_no, record, reappeared=reappeared)
    _record_state(conn, "rating_history", code, run_no, record, reappeared=reappeared)
    if old_product is None:
        if had_complete_run:
            _add_event(conn, run_no, code, "new_arrival")
    elif reappeared:
        _add_event(conn, run_no, code, "reappeared")

    current_price = record.get("price")
    if old_price is not None:
        price = old_price["price"]
        if price is not None and current_price is not None and price != current_price:
            event_type = "price_drop" if current_price < price else "price_rise"
            _add_event(conn, run_no, code, event_type, price, current_price)

    if old_stock is not None:
        before, after = old_stock["stock_status"], record.get("stock_status")
        if (before, after) == ("inStock", "outOfStock"):
            _add_event(conn, run_no, code, "out_of_stock", before, after)
        elif (before, after) == ("outOfStock", "inStock"):
            _add_event(conn, run_no, code, "restocked", before, after)


def _record_absences(conn: sqlite3.Connection, run_no: int, crawl_date: str) -> None:
    conn.execute(
        """INSERT INTO events (run_no, code, type, last_seen_run)
           SELECT ?, code, 'disappeared', last_seen_run FROM products
           WHERE listed = 1 AND last_seen_run < ? AND missing_since_date < ?""",
        (run_no, run_no, crawl_date),
    )
    conn.execute(
        """UPDATE products
           SET listed = (missing_since_date IS NULL OR missing_since_date = ?),
               missing_since_date = COALESCE(missing_since_date, ?)
           WHERE listed = 1 AND last_seen_run < ?""",
        (crawl_date, crawl_date, run_no),
    )


def _run_status(conn: sqlite3.Connection, run: _Run) -> str:
    if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run.run_id,)).fetchone():
        return "unchanged"
    newest = conn.execute(
        "SELECT started_at_utc, run_id FROM runs ORDER BY run_no DESC LIMIT 1"
    ).fetchone()
    if newest is not None and (run.started_at_utc, run.run_id) < tuple(newest):
        return "refused"
    return "new"


_ABSENCE_REASONS = {
    "incomplete_crawl": "抓取批次不完整",
    "invalid_fields": "有商品欄位格式不符",
    "below_total_results": "商品數低於回報總數，或回報未提供總數",
    "below_previous_size": "商品數低於前一有效批次的 97%",
    "too_many_missing": "新缺席商品超過先前在架商品的 2%",
}


def _absence_reason(
    run: _Run, batch: _Batch, previous: int | None, listed: int, newly_missing: int,
) -> str | None:
    if batch.invalid_fields:
        return "invalid_fields"
    if not run.complete:
        return "incomplete_crawl"
    if run.total_results is None or run.unique_products < run.total_results:
        return "below_total_results"
    if previous is not None and run.unique_products * 100 < previous * 97:
        return "below_previous_size"
    if newly_missing * 100 > listed * 2:
        return "too_many_missing"
    return None


def _ingest_run(conn: sqlite3.Connection, run: _Run, batch: _Batch) -> str | None:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        had_complete_run = conn.execute("SELECT 1 FROM runs WHERE complete = 1 LIMIT 1").fetchone()
        previous = conn.execute(
            "SELECT unique_products FROM runs WHERE absence_usable = 1 ORDER BY run_no DESC LIMIT 1"
        ).fetchone()
        previous_count = previous["unique_products"] if previous is not None else None
        # Use the existing catalog as the denominator so a wave of new listings
        # cannot hide the loss of existing products.
        listed = conn.execute("SELECT COUNT(*) FROM products WHERE listed = 1").fetchone()[0]
        run_no = conn.execute(
            """INSERT INTO runs (
                   run_id, started_at, finished_at, started_at_utc, crawl_date, complete,
                   total_results, unique_products, stop_reason, invalid_products, invalid_fields
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run.run_id, run.started_at, run.finished_at, run.started_at_utc, run.crawl_date,
             run.complete, run.total_results, run.unique_products, run.stop_reason,
             batch.invalid_products, batch.invalid_fields),
        ).lastrowid
        for record in batch.records:
            _record_product(conn, run_no, record, had_complete_run is not None)
        newly_missing = conn.execute(
            """SELECT COUNT(*) FROM products
               WHERE listed = 1 AND last_seen_run < ? AND missing_since_date IS NULL""",
            (run_no,),
        ).fetchone()[0]
        reason = _absence_reason(run, batch, previous_count, listed, newly_missing)
        conn.execute(
            """UPDATE runs SET absence_usable = ?, absence_reason = ?,
                   previous_absence_unique_products = ?, listed_products = ?, newly_missing_products = ?
               WHERE run_no = ?""",
            (reason is None, reason, previous_count, listed, newly_missing, run_no),
        )
        if reason is None:
            _record_absences(conn, run_no, run.crawl_date)
    if reason is not None and (run.complete or batch.invalid_fields):
        return (
            f"{run.run_id} 不計入缺席判定：{_ABSENCE_REASONS[reason]}"
            f"（商品 {run.unique_products}／回報 {run.total_results}，"
            f"前一有效批次 {previous_count}，新缺席 {newly_missing}／先前在架 {listed}）"
        )
    return None


def _commit_batch(conn: sqlite3.Connection, run: _Run, batch: _Batch, result: IngestResult) -> None:
    warning = _ingest_run(conn, run, batch)
    result.ingested += 1
    result.invalid_products += batch.invalid_products
    result.invalid_fields += batch.invalid_fields
    if warning is not None:
        result.warnings.append(warning)
    if batch.invalid_fields:
        result.warnings.append(
            f"{run.run_id} 有 {batch.invalid_products} 件商品、{batch.invalid_fields} 個欄位"
            f"改存 NULL：{'、'.join(batch.invalid_samples)}"
        )


def _validated_batch(folder: Path, run: _Run, result: IngestResult) -> _Batch | None:
    try:
        return _read_products(folder, run)
    except SnapshotError as exc:
        result.skipped.append(f"略過 {run.run_id}：{exc}")
        return None


def _ingest_directory(conn: sqlite3.Connection, folder: Path) -> IngestResult:
    result = IngestResult()
    for run in _snapshot_runs(folder, result):
        status = _run_status(conn, run)
        if status == "unchanged":
            result.unchanged += 1
            continue
        batch = _validated_batch(folder, run, result)
        if batch is None:
            continue
        if status == "refused":
            result.refused.append(f"拒絕 {run.run_id}：早於最新入庫批次，請執行 db-rebuild 重建。")
            continue
        _commit_batch(conn, run, batch, result)
    return result


@contextmanager
def _database_lock(directory: Path, *, exclusive: bool = False) -> Iterator[None]:
    # Lock the directory so replacing the database does not replace the lock.
    # Read connections share the lock and cannot see a partially moved journal.
    from fcntl import LOCK_EX, LOCK_SH, flock

    fd = os.open(directory, os.O_RDONLY)
    try:
        flock(fd, LOCK_EX if exclusive else LOCK_SH)
        yield
    finally:
        os.close(fd)


def _sidecar(db: Path, suffix: str) -> Path:
    return db.with_name(db.name + suffix)


def _clean_staged_files(db: Path) -> None:
    cutoff = time.time() - 3600
    prefix = f".{db.name}."
    suffixes = (".tmp", *(".tmp" + suffix for suffix in _SIDECARS))
    for path in db.parent.iterdir():
        if path.name.startswith(prefix) and path.name.endswith(suffixes):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                path.unlink()


def ingest_directory(
    snapshots: str | Path = DEFAULT_SNAPSHOTS, db_path: str | Path = DEFAULT_DB,
) -> IngestResult:
    folder, db = Path(snapshots), Path(db_path)
    db.parent.mkdir(parents=True, exist_ok=True)
    with _database_lock(db.parent, exclusive=True):
        _clean_staged_files(db)
        with closing(_connect(db)) as conn:
            _check_schema(conn, initialize=True)
            return _ingest_directory(conn, folder)


def _read_existing_runs(db: Path) -> set[str]:
    with closing(_connect(db, mode="rw")) as conn:
        app_id = conn.execute("PRAGMA application_id").fetchone()[0]
        if app_id == APPLICATION_ID:
            columns = conn.execute("PRAGMA table_info(runs)")
            if any(column["name"] == "run_id" for column in columns):
                return {row["run_id"] for row in conn.execute("SELECT run_id FROM runs")}
            return set()
        if (
            app_id == 0 and conn.execute("PRAGMA user_version").fetchone()[0] == 0
            and not conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        ):
            return set()
    raise PriceDBError("無法使用此價格資料庫：目標是其他有效的 SQLite 資料庫。")


def _existing_runs(db: Path, result: IngestResult) -> set[str]:
    try:
        with db.open("rb") as source:
            header = source.read(100)
    except FileNotFoundError:
        return set()
    if not header:
        return set()

    ours = len(header) >= 72 and int.from_bytes(header[68:72], "big") == APPLICATION_ID
    if not ours and not header.startswith(b"SQLite format 3\0"):
        raise PriceDBError("目標檔案沒有可辨識的 SQLite 標頭，無法重建。")

    try:
        if ours:
            # Opening read-write lets SQLite recover a hot journal before we
            # inspect the committed run IDs or move leftover sidecars.
            return _read_existing_runs(db)
        # Probe an unrecognized SQLite file on a copy. Opening the target in
        # write mode could otherwise recover a foreign database's hot journal.
        with tempfile.TemporaryDirectory(prefix="pricedb-probe-") as scratch:
            probe = Path(scratch) / db.name
            shutil.copyfile(db, probe)
            for suffix in ("-journal", "-wal"):
                original = _sidecar(db, suffix)
                if original.exists():
                    shutil.copyfile(original, _sidecar(probe, suffix))
            return _read_existing_runs(probe)
    except sqlite3.DatabaseError as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (
            sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB,
        ):
            raise
        result.warnings.append("原資料庫毀損，無法核對原有批次。")
        return set()


def _publish_rebuild(staged: Path, db: Path) -> None:
    os.chmod(staged, 0o644)
    quarantined = []
    # SQLite already recovered any readable target. Move remaining sidecars
    # off the target path before publishing, and restore them on failure.
    try:
        for suffix in _SIDECARS:
            original, aside = _sidecar(db, suffix), _sidecar(staged, suffix)
            try:
                original.rename(aside)
            except FileNotFoundError:
                continue
            quarantined.append((original, aside))
        os.replace(staged, db)
    except BaseException:
        for original, aside in reversed(quarantined):
            aside.rename(original)
        raise
    for _, aside in quarantined:
        aside.unlink()


def rebuild_database(
    snapshots: str | Path = DEFAULT_SNAPSHOTS, db_path: str | Path = DEFAULT_DB,
    *, allow_skipped: bool = False, force: bool = False,
) -> IngestResult:
    """Validate snapshots before building and publish with a single replace."""
    folder, db = Path(snapshots), Path(db_path)
    db.parent.mkdir(parents=True, exist_ok=True)
    with _database_lock(db.parent, exclusive=True):
        _clean_staged_files(db)
        result = IngestResult()
        # Validate the full input set first without holding years of snapshots in memory.
        runs = [
            run for run in _snapshot_runs(folder, result)
            if _validated_batch(folder, run, result) is not None
        ]
        if result.skipped and (not allow_skipped or not runs):
            raise RebuildBlocked(result)
        if not runs:
            raise PriceDBError("找不到可入庫的批次，重建未發布。")

        fd, name = tempfile.mkstemp(dir=db.parent, prefix=f".{db.name}.", suffix=".tmp")
        os.close(fd)
        staged = Path(name)
        try:
            with closing(_connect(staged)) as conn:
                _check_schema(conn, initialize=True)
                for run in runs:
                    batch = _validated_batch(folder, run, result)
                    if batch is None:
                        # A pair changed after validation. Retry from a stable source set.
                        raise RebuildBlocked(result)
                    _commit_batch(conn, run, batch, result)
            missing = sorted(_existing_runs(db, result) - {run.run_id for run in runs})
            if missing:
                details = f"原資料庫有 {len(missing)} 批不在本次快照：{'、'.join(missing[:_SAMPLE_LIMIT])}"
                if not force:
                    result.refused.append(f"{details}。若確定移除，請加上 --force。")
                    raise RebuildBlocked(result)
                result.warnings.append(f"{details}，已依 --force 同意移除。")
            _publish_rebuild(staged, db)
            return result
        finally:
            staged.unlink(missing_ok=True)


def _latest_join(table: str, alias: str) -> str:
    return f"""
        JOIN {table} {alias} ON {alias}.code = p.code
        AND {alias}.from_run = (SELECT MAX(from_run) FROM {table} WHERE code = p.code)
    """


def _history_columns(table: str, alias: str) -> str:
    return ", ".join(f"{alias}.{field}" for field in _HISTORY_FIELDS[table])


_LATEST_COLUMNS = f"""
    p.code, {", ".join(f"p.{field}" for field in _PRODUCT_FIELDS)}, p.listed,
    first.run_id AS first_seen_run, first.crawl_date AS first_seen_date,
    last.run_id AS last_seen_run, last.crawl_date AS last_seen_date,
    {_history_columns("price_history", "price")},
    {_history_columns("stock_history", "stock")},
    {_history_columns("rating_history", "rating")}
"""
_LATEST_FROM = f"""
    FROM products p
    JOIN runs first ON first.run_no = p.first_seen_run
    JOIN runs last ON last.run_no = p.last_seen_run
    {_latest_join("price_history", "price")}
    {_latest_join("stock_history", "stock")}
    {_latest_join("rating_history", "rating")}
"""


def _extreme_join(alias: str, aggregate: str) -> str:
    return f"""
        LEFT JOIN price_history {alias} ON {alias}.code = p.code
        AND {alias}.from_run = (
            SELECT MIN(from_run) FROM price_history
            WHERE code = p.code AND price = (
                SELECT {aggregate}(price) FROM price_history
                WHERE code = p.code AND price IS NOT NULL
            )
        )
        LEFT JOIN runs {alias}_run ON {alias}_run.run_no = {alias}.from_run
    """


def _as_public_row(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    for key in (*_BOOL_FIELDS, "listed"):
        if result.get(key) is not None:
            result[key] = bool(result[key])
    if result.get("category_path") is not None:
        result["category_path"] = json.loads(result["category_path"])
    return result


class PriceDB:
    """Read-only queries for the site generator. Use as a context manager."""

    def __init__(self, db_path: str | Path = DEFAULT_DB) -> None:
        db = Path(db_path)
        with ExitStack() as resources:
            resources.enter_context(_database_lock(db.parent))
            self._conn = resources.enter_context(closing(_connect(db, mode="ro")))
            try:
                _check_schema(self._conn)
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) in (
                    sqlite3.SQLITE_READONLY_ROLLBACK, sqlite3.SQLITE_READONLY_RECOVERY,
                ):
                    raise PriceDBError("價格資料庫的 SQLite 日誌需要復原，請先執行 db-ingest。") from exc
                raise
            self._resources = resources.pop_all()

    def __enter__(self) -> PriceDB:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._resources.close()

    def all_products(self) -> list[dict[str, Any]]:
        """Include unlisted products and date each extreme at its first observation."""
        sql = f"""
            SELECT {_LATEST_COLUMNS},
                   low.price AS low_price, low_run.crawl_date AS low_date,
                   high.price AS high_price, high_run.crawl_date AS high_date
            {_LATEST_FROM}
            {_extreme_join("low", "MIN")}
            {_extreme_join("high", "MAX")}
            ORDER BY p.code
        """
        return [_as_public_row(row) for row in self._conn.execute(sql)]

    def site_calendar(self) -> list[dict[str, Any]]:
        """Read crawl dates and identify runs with provable full membership.

        Only codes whose first and last sightings bracket a run could have
        been seen in it. When that upper bound equals the number of records,
        every candidate was observed, even if its histories did not change.
        """
        sql = """
            WITH edges AS (
                SELECT first_seen_run AS run_no, COUNT(*) AS delta FROM products GROUP BY 1
                UNION ALL
                SELECT last_seen_run + 1, -COUNT(*) FROM products GROUP BY 1
            ), deltas AS (
                SELECT run_no, SUM(delta) AS delta FROM edges GROUP BY run_no
            ), calendar AS (
                SELECT runs.run_no, crawl_date, complete, unique_products,
                       SUM(COALESCE(delta, 0)) OVER (ORDER BY runs.run_no) AS candidates
                FROM runs LEFT JOIN deltas USING (run_no)
            )
            SELECT run_no, crawl_date, complete, unique_products = candidates AS full_membership
            FROM calendar ORDER BY run_no
        """
        return [dict(row) for row in self._conn.execute(sql)]

    def site_product_timeline(
        self, code: str, run_dates: dict[int, str], full_membership: list[int],
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return the last confirmed sighting per date and the delisting date.

        History interval endpoints prove a sighting. Interior runs without
        provable membership are ambiguous and contribute no chart points.
        The supplied calendar ends at the site's reference date.
        """
        intervals = [
            list(self._conn.execute(
                f"SELECT * FROM {table} WHERE code = ? ORDER BY from_run", (code,),
            ))
            for table in _HISTORY_FIELDS
        ]
        if not intervals[0] or not run_dates:
            return [], None
        first, last = intervals[0][0]["from_run"], intervals[0][-1]["to_run"]
        observed = set(full_membership[bisect_left(full_membership, first):bisect_right(full_membership, last)])
        for history in intervals:
            observed.update(row[key] for row in history for key in ("from_run", "to_run"))
        observed_days = {run_dates[run]: run for run in sorted(observed) if run in run_dates}
        listing = list(self._conn.execute(
            """SELECT run_no, type FROM events
               WHERE code = ? AND type IN ('disappeared', 'reappeared')
                 AND run_no BETWEEN ? AND ? ORDER BY run_no""",
            (code, first, next(reversed(run_dates))),
        ))
        breaks = [row["run_no"] for row in listing if row["type"] == "disappeared"]
        delisted = run_dates[listing[-1]["run_no"]] if listing and listing[-1]["type"] == "disappeared" else None

        cursors = [0] * len(intervals)
        daily = []
        previous_run = first
        for day, run in observed_days.items():
            point = {"date": day, "break_before": bisect_right(breaks, run) > bisect_right(breaks, previous_run)}
            for i, fields in enumerate(_HISTORY_FIELDS.values()):
                history = intervals[i]
                while cursors[i] + 1 < len(history) and history[cursors[i] + 1]["from_run"] <= run:
                    cursors[i] += 1
                state = history[cursors[i]]
                point.update((key, state[key]) for key in fields)
            if point["hide_price"]:
                for key in ("price", "base_price", "price_per_unit"):
                    point[key] = None
            daily.append(point)
            previous_run = run
        return daily, delisted

    def product_history(self, code: str) -> dict[str, list[dict[str, Any]]]:
        """Return price, stock and rating intervals in observation order.

        Endpoints are inclusive Taipei dates of actual observations. For a chart,
        when intervals overlap on a date, use the last interval covering that
        date, including a NULL state. An interval does not prove a sighting on
        every intervening date. A reappearance always begins a new interval.
        """
        histories = {}
        with self._conn:
            self._conn.execute("BEGIN")
            for table in _HISTORY_FIELDS:
                sql = f"""
                    SELECT {_history_columns(table, "h")},
                           first.run_id AS from_run, first.crawl_date AS from_date,
                           last.run_id AS to_run, last.crawl_date AS to_date
                    FROM {table} h
                    JOIN runs first ON first.run_no = h.from_run
                    JOIN runs last ON last.run_no = h.to_run
                    WHERE h.code = ?
                    ORDER BY h.from_run
                """
                histories[table.removesuffix("_history")] = [
                    _as_public_row(row) for row in self._conn.execute(sql, (code,))
                ]
        return histories

    def recent_events(
        self, reference_date: date, days: int, event_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read N calendar dates ending on reference_date, inclusive."""
        if days < 1:
            raise ValueError("days 必須大於 0")
        if event_type is not None and event_type not in EVENT_TYPES:
            raise ValueError(f"未知的事件類型 {event_type}")
        start = reference_date - timedelta(days=days - 1)
        params = (start.isoformat(), reference_date.isoformat())
        type_filter = ""
        if event_type is not None:
            type_filter = "AND e.type = ?"
            params += (event_type,)
        sql = f"""
            SELECT e.code, p.name, e.type, r.run_id, r.crawl_date, e.old_value, e.new_value,
                   last.run_id AS last_seen_run, last.crawl_date AS last_seen_date
            FROM runs r JOIN events e ON e.run_no = r.run_no
            JOIN products p ON p.code = e.code
            LEFT JOIN runs last ON last.run_no = e.last_seen_run
            WHERE r.crawl_date BETWEEN ? AND ? {type_filter}
            ORDER BY r.run_no DESC, e.code, e.type
        """
        return [dict(row) for row in self._conn.execute(sql, params)]

    def current_all_time_lows(self, reference_date: date | None = None) -> list[dict[str, Any]]:
        """Return listed lows, with new/returning status for a site date.

        The dated query keeps the last price state for each Taipei date with
        a state change. Dates without a state change cannot change its status.
        """
        if reference_date is not None:
            sql = """
                WITH daily AS (
                    SELECT h.code, r.crawl_date,
                           CASE WHEN COALESCE(h.hide_price, 0) = 0 THEN h.price END AS price,
                           ROW_NUMBER() OVER (PARTITION BY h.code, r.crawl_date ORDER BY h.from_run DESC) AS n
                    FROM price_history h JOIN runs r ON r.run_no = h.from_run
                    WHERE r.crawl_date <= :reference
                ), listing AS (
                    SELECT e.code, e.type,
                           ROW_NUMBER() OVER (PARTITION BY e.code ORDER BY e.run_no DESC) AS n
                    FROM events e JOIN runs r ON r.run_no = e.run_no
                    WHERE e.type IN ('disappeared', 'reappeared') AND r.crawl_date <= :reference
                )
                SELECT daily.code, daily.price
                FROM daily LEFT JOIN listing ON listing.code = daily.code AND listing.n = 1
                WHERE daily.n = 1 AND COALESCE(listing.type, '') <> 'disappeared'
                ORDER BY daily.code, daily.crawl_date
            """
            rows = self._conn.execute(sql, {"reference": reference_date.isoformat()})
            lows = []
            for code, observations in groupby(rows, key=itemgetter("code")):
                prices = [row["price"] for row in observations]
                current = prices.pop()
                if current is None:
                    continue
                # The prior minimum ends where the current price first took
                # effect. Unpublished prices do not show a price change.
                previous = [price for price in prices if price is not None]
                while previous and previous[-1] == current:
                    previous.pop()
                if previous:
                    prior_low = min(previous)
                    if current <= prior_low:
                        lows.append({
                            "code": code, "price": current, "prior_low": prior_low,
                            "status": "new" if current < prior_low else "tie",
                        })
            return lows
        sql = f"""
            SELECT {_LATEST_COLUMNS}
            {_LATEST_FROM}
            WHERE p.listed = 1 AND COALESCE(price.hide_price, 0) = 0 AND price.price < (
                SELECT MIN(prior.price) FROM price_history prior
                WHERE prior.code = p.code AND prior.price <> price.price AND COALESCE(prior.hide_price, 0) = 0
            )
            ORDER BY p.code
        """
        return [_as_public_row(row) for row in self._conn.execute(sql)]

    def promotions_ending(self, reference_date: date, days: int) -> list[dict[str, Any]]:
        """Return started promotions on listed products ending in 0..N days."""
        if days < 0:
            raise ValueError("days 不可小於 0")
        end = reference_date + timedelta(days=days)
        sql = f"""
            SELECT {_LATEST_COLUMNS}
            {_LATEST_FROM}
            WHERE p.listed = 1 AND price.promo_end_date BETWEEN ? AND ?
                  AND (price.promo_start_date IS NULL OR price.promo_start_date <= ?)
            ORDER BY price.promo_end_date, p.code
        """
        start = reference_date.isoformat()
        params = (start, end.isoformat(), start)
        return [_as_public_row(row) for row in self._conn.execute(sql, params)]
