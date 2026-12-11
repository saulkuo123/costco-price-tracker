"""Rebuildable price history from crawl-all snapshot pairs."""

from __future__ import annotations

import gzip
import json
import math
import os
import sqlite3
import tempfile
import zlib
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_DB = "data/prices.db"
DEFAULT_SNAPSHOTS = "data/snapshots"
TAIPEI = ZoneInfo("Asia/Taipei")
SCHEMA_VERSION = 1
APPLICATION_ID = 0x43505450  # CPTP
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
        "price_per_unit", "hide_price", "promo_end_date",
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
    stop_reason TEXT NOT NULL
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
    PRIMARY KEY (run_no, code, type)
) WITHOUT ROWID;
CREATE INDEX runs_by_date ON runs (crawl_date, run_no);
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


def _connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    target = path.resolve().as_uri() + "?mode=ro" if read_only else path
    conn = sqlite3.connect(target, uri=read_only)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _check_schema(conn: sqlite3.Connection, *, initialize: bool = False) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    app_id = conn.execute("PRAGMA application_id").fetchone()[0]
    if version == SCHEMA_VERSION and app_id == APPLICATION_ID:
        return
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
    if not isinstance(value, str):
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
    except FileNotFoundError as exc:
        raise SnapshotError("缺少 .run.json 完成標記") from exc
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
    run_ids = set()
    for path in folder.iterdir():
        if path.name.startswith("."):
            continue
        for suffix in (".run.json", ".jsonl.gz"):
            if path.name.endswith(suffix):
                run_ids.add(path.name.removesuffix(suffix))
    runs = []
    for run_id in sorted(run_ids):
        try:
            runs.append(_read_run(folder, run_id))
        except SnapshotError as exc:
            result.skipped.append(f"略過 {run_id}：{exc}")
    return sorted(runs, key=lambda run: (run.started_at_utc, run.run_id))


_TEXT_FIELDS = (
    "name", "english_name", "url", "image_url", "unit_type", "currency", "stock_status",
    "promo_start", "promo_end",
)
_BOOL_FIELDS = (
    "warehouse_pickup_only", "warehouse_fulfilled", "available_for_pickup",
    "is_base_product", "purchasable", "hide_price",
)
_NUMBER_FIELDS = ("price", "base_price", "discount_amount", "price_per_unit", "average_rating")
_COUNT_FIELDS = ("max_order_quantity", "review_count")


def _read_product(line: str) -> dict[str, Any]:
    record = json.loads(line)
    if not isinstance(record, dict) or not _text(record.get("code")) or not record["code"].strip():
        raise ValueError("商品必須有非空的 code 字串")
    for fields, valid in (
        (_TEXT_FIELDS, _text), (_BOOL_FIELDS, lambda value: type(value) is bool),
        (_NUMBER_FIELDS, _number), (_COUNT_FIELDS, _count),
    ):
        for key in fields:
            if record.get(key) is not None and not valid(record[key]):
                raise ValueError(f"{key} 欄位格式不符")
    category = record.get("category_path")
    if category is not None:
        if not isinstance(category, list) or not all(map(_text, category)):
            raise ValueError("category_path 必須為字串陣列或 null")
        record["category_path"] = json.dumps(category, ensure_ascii=False, separators=(",", ":"))
    for key in _NUMBER_FIELDS:
        if record.get(key) is not None:
            record[key] = float(record[key])
    promo_end = record.get("promo_end")
    record["promo_end_date"] = (
        _timestamp(promo_end).astimezone(TAIPEI).date().isoformat()
        if promo_end is not None else None
    )
    if record.get("promo_start") is not None:
        _timestamp(record["promo_start"])
    return record


def _read_products(folder: Path, run: _Run) -> list[dict[str, Any]]:
    path = folder / f"{run.run_id}.jsonl.gz"
    records = []
    codes = set()
    try:
        if path.stat().st_size == 0:
            raise SnapshotError(".jsonl.gz 快照為空檔案")
        with gzip.open(path, "rt", encoding="utf-8") as source:
            for line_no, line in enumerate(source, start=1):
                try:
                    record = _read_product(line)
                    code = record["code"]
                    if code in codes:
                        raise ValueError(f"重複商品 code {code}")
                except (ValueError, OverflowError, RecursionError) as exc:
                    raise SnapshotError(f"快照第 {line_no} 行無效（{exc}）") from exc
                codes.add(code)
                records.append(record)
    except FileNotFoundError as exc:
        raise SnapshotError("缺少 .jsonl.gz 快照") from exc
    except (OSError, EOFError, UnicodeError, zlib.error) as exc:
        raise SnapshotError(f"無法讀取 .jsonl.gz 快照（{exc}）") from exc
    if len(records) != run.unique_products:
        raise SnapshotError(
            f"快照有 {len(records)} 行，unique_products 為 {run.unique_products}"
        )
    return records


def _record_state(
    conn: sqlite3.Connection, table: str, code: str, run_no: int, record: dict[str, Any],
) -> sqlite3.Row | None:
    fields = _HISTORY_FIELDS[table]
    values = tuple(record.get(field) for field in fields)
    old_row = conn.execute(
        f"SELECT from_run, {', '.join(fields)} FROM {table} "
        "WHERE code = ? ORDER BY from_run DESC LIMIT 1", (code,),
    ).fetchone()
    if old_row is not None and tuple(old_row)[1:] == values:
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
    conn.execute(
        _PRODUCT_UPSERT, (code, *(record.get(key) for key in _PRODUCT_FIELDS), run_no, run_no),
    )
    old_price = _record_state(conn, "price_history", code, run_no, record)
    old_stock = _record_state(conn, "stock_history", code, run_no, record)
    _record_state(conn, "rating_history", code, run_no, record)
    if old_product is None:
        if had_complete_run:
            _add_event(conn, run_no, code, "new_arrival")
    elif not old_product["listed"]:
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
        """INSERT INTO events (run_no, code, type)
           SELECT ?, code, 'disappeared' FROM products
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


def _ingest_run(conn: sqlite3.Connection, run: _Run, records: list[dict[str, Any]]) -> None:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        had_complete_run = conn.execute("SELECT 1 FROM runs WHERE complete = 1 LIMIT 1").fetchone()
        run_no = conn.execute(
            """INSERT INTO runs (
                   run_id, started_at, finished_at, started_at_utc, crawl_date, complete,
                   total_results, unique_products, stop_reason
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run.run_id, run.started_at, run.finished_at, run.started_at_utc, run.crawl_date,
             run.complete, run.total_results, run.unique_products, run.stop_reason),
        ).lastrowid
        for record in records:
            _record_product(conn, run_no, record, had_complete_run is not None)
        if run.complete:
            _record_absences(conn, run_no, run.crawl_date)


def _ingest_directory(conn: sqlite3.Connection, folder: Path) -> IngestResult:
    result = IngestResult()
    for run in _snapshot_runs(folder, result):
        status = _run_status(conn, run)
        if status == "unchanged":
            result.unchanged += 1
            continue
        try:
            records = _read_products(folder, run)
        except SnapshotError as exc:
            result.skipped.append(f"略過 {run.run_id}：{exc}")
            continue
        if status == "refused":
            result.refused.append(f"拒絕 {run.run_id}：早於最新入庫批次，請執行 db-rebuild 重建。")
            continue
        _ingest_run(conn, run, records)
        result.ingested += 1
    return result


@contextmanager
def _writer_lock(directory: Path) -> Iterator[None]:
    # Coordinate incremental writers and atomic rebuild publication, including first creation.
    # Keep the lock on the directory so replacing the database never replaces the lock.
    from fcntl import LOCK_EX, flock

    fd = os.open(directory, os.O_RDONLY)
    try:
        flock(fd, LOCK_EX)
        yield
    finally:
        os.close(fd)


def ingest_directory(
    snapshots: str | Path = DEFAULT_SNAPSHOTS, db_path: str | Path = DEFAULT_DB,
) -> IngestResult:
    folder, db = Path(snapshots), Path(db_path)
    db.parent.mkdir(parents=True, exist_ok=True)
    with _writer_lock(db.parent), closing(_connect(db)) as conn:
        _check_schema(conn, initialize=True)
        return _ingest_directory(conn, folder)


def rebuild_database(
    snapshots: str | Path = DEFAULT_SNAPSHOTS, db_path: str | Path = DEFAULT_DB,
) -> IngestResult:
    """Publish a replacement only if the whole available snapshot set is valid."""
    folder, db = Path(snapshots), Path(db_path)
    db.parent.mkdir(parents=True, exist_ok=True)
    with _writer_lock(db.parent):
        fd, name = tempfile.mkstemp(dir=db.parent, prefix=f".{db.name}.", suffix=".tmp")
        os.close(fd)
        staged = Path(name)
        try:
            with closing(_connect(staged)) as conn:
                _check_schema(conn, initialize=True)
                result = _ingest_directory(conn, folder)
            if result.skipped or result.refused or not result.ingested:
                details = result.skipped + result.refused or ["找不到可入庫的批次。"]
                raise PriceDBError("重建失敗，保留原有資料庫。\n" + "\n".join(details))
            if db.exists() and db.stat().st_size:
                with closing(_connect(db, read_only=True)) as conn:
                    _check_schema(conn)
                if any(db.with_name(db.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                    raise PriceDBError("重建失敗，目標資料庫仍有 SQLite 日誌。")
            os.replace(staged, db)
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
        self._conn = _connect(Path(db_path), read_only=True)
        try:
            _check_schema(self._conn)
        except BaseException:
            self._conn.close()
            raise

    def __enter__(self) -> PriceDB:
        return self

    def __exit__(self, *exc: object) -> None:
        self._conn.close()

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

    def product_history(self, code: str) -> dict[str, list[dict[str, Any]]]:
        """Return price, stock and rating intervals in observation order.

        Endpoints are inclusive Taipei dates of actual observations. For a chart,
        when intervals overlap on a date, use the last interval covering that
        date, including a NULL state. An interval does not prove a sighting on
        every intervening date.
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
            SELECT e.code, p.name, e.type, r.run_id, r.crawl_date, e.old_value, e.new_value
            FROM runs r JOIN events e ON e.run_no = r.run_no
            JOIN products p ON p.code = e.code
            WHERE r.crawl_date BETWEEN ? AND ? {type_filter}
            ORDER BY r.run_no DESC, e.code, e.type
        """
        return [dict(row) for row in self._conn.execute(sql, params)]

    def current_all_time_lows(self) -> list[dict[str, Any]]:
        """Return listed products strictly below any different observed price."""
        sql = f"""
            SELECT {_LATEST_COLUMNS}
            {_LATEST_FROM}
            WHERE p.listed = 1 AND price.price < (
                SELECT MIN(prior.price) FROM price_history prior
                WHERE prior.code = p.code AND prior.price <> price.price
            )
            ORDER BY p.code
        """
        return [_as_public_row(row) for row in self._conn.execute(sql)]

    def promotions_ending(self, reference_date: date, days: int) -> list[dict[str, Any]]:
        """Return listed products with current promotions ending in 0..N days."""
        if days < 0:
            raise ValueError("days 不可小於 0")
        end = reference_date + timedelta(days=days)
        sql = f"""
            SELECT {_LATEST_COLUMNS}
            {_LATEST_FROM}
            WHERE p.listed = 1 AND price.promo_end_date BETWEEN ? AND ?
            ORDER BY price.promo_end_date, p.code
        """
        params = (reference_date.isoformat(), end.isoformat())
        return [_as_public_row(row) for row in self._conn.execute(sql, params)]
