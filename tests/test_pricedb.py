from __future__ import annotations

import gzip
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from costco_tracker.cli import main
from costco_tracker.pricedb import (
    PriceDB,
    PriceDBError,
    ingest_directory,
    rebuild_database,
)

_TABLES = ("runs", "products", "price_history", "stock_history", "rating_history", "events")


def product(code: str, **changes) -> dict:
    values = {
        "code": code,
        "name": f"商品 {code}",
        "english_name": f"Product {code}",
        "url": None,
        "category_path": ["家電", "清潔"],
        "image_url": None,
        "price": 100.0,
        "base_price": 100.0,
        "currency": "TWD",
        "discount_amount": None,
        "promo_start": None,
        "promo_end": None,
        "stock_status": "inStock",
        "average_rating": None,
        "review_count": None,
        "price_per_unit": None,
        "unit_type": None,
        "warehouse_pickup_only": False,
        "warehouse_fulfilled": False,
        "available_for_pickup": None,
        "purchasable": True,
        "hide_price": False,
        "is_base_product": False,
        "max_order_quantity": None,
    }
    return values | changes


def snapshot(
    folder: Path,
    day: int,
    *records: dict,
    hour: int = 12,
    complete: bool = True,
    started_at: str | None = None,
    **metadata,
) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    run_id = f"202612{day:02d}T{hour:02d}0000"
    started_at = started_at or f"2026-12-{day:02d}T{hour:02d}:00:00+08:00"
    snapshot_file = f"{run_id}.jsonl.gz"
    with gzip.open(folder / snapshot_file, "wt", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    meta = {
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": started_at,
        "total_results": len(records),
        "unique_products": len(records),
        "stop_reason": "completed" if complete else "max_pages_reached",
        "complete": complete,
        "snapshot_file": snapshot_file,
    }
    (folder / f"{run_id}.run.json").write_text(json.dumps(meta | metadata), encoding="utf-8")
    return run_id


def database_content(path: Path) -> dict:
    with closing(sqlite3.connect(path)) as conn:
        return {table: conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                for table in _TABLES}


def test_baseline_and_idempotent_reingest(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    baseline = snapshot(folder, 1, product("001", price=None, stock_status="outOfStock"))
    assert ingest_directory(folder, db).ingested == 1
    before = database_content(db)
    second = ingest_directory(folder, db)
    assert (second.ingested, second.unchanged, second.skipped) == (0, 1, [])
    assert database_content(db) == before
    assert len(before["price_history"]) == 1

    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 1), 1) == []
        [item] = prices.all_products()
        assert item["code"] == "001"
        assert item["first_seen_run"] == item["last_seen_run"] == baseline
        assert item["price"] is item["low_price"] is item["high_price"] is None
        assert item["listed"] is True
        assert item["category_path"] == ["家電", "清潔"]
        assert item["warehouse_pickup_only"] is False
        assert item["available_for_pickup"] is None
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_events_and_explicit_date_range(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    second = snapshot(folder, 2, product("a", price=0.0, stock_status="outOfStock"), product("b"))
    third = snapshot(folder, 3, product("a", price=100.0, stock_status="inStock"), product("b"))
    assert ingest_directory(folder, db).ingested == 3

    with PriceDB(db) as prices:
        previous = prices.recent_events(date(2026, 12, 2), 2)
        assert {(e["type"], e["run_id"], e["old_value"], e["new_value"]) for e in previous} == {
            ("price_drop", second, 100.0, 0.0),
            ("out_of_stock", second, "inStock", "outOfStock"),
            ("new_arrival", second, None, None),
        }
        latest = prices.recent_events(date(2026, 12, 3), 1)
        assert {(e["type"], e["run_id"], e["old_value"], e["new_value"]) for e in latest} == {
            ("price_rise", third, 0.0, 100.0),
            ("restocked", third, "outOfStock", "inStock"),
        }
        assert prices.recent_events(date(2026, 12, 3), 1, "price_drop") == []
        assert prices.recent_events(date(2026, 12, 3), 2, "price_drop") == [
            event for event in previous if event["type"] == "price_drop"
        ]
        with pytest.raises(ValueError, match="days 必須大於 0"):
            prices.recent_events(date(2026, 12, 3), 0)
        with pytest.raises(ValueError, match="未知的事件類型"):
            prices.recent_events(date(2026, 12, 3), 1, "made_up")


def test_incomplete_baselines_null_values_and_unknown_stock(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"), complete=False, total_results=None)
    snapshot(folder, 2, product("a", price=None, stock_status="unknown"), product("b"), complete=False)
    snapshot(folder, 3, product("a", price=120, stock_status="outOfStock"), product("c"))
    snapshot(folder, 4, product("a", price=None, stock_status=None), product("d"), complete=False)
    snapshot(folder, 5, product("a", price=120, stock_status="inStock"), complete=False)
    ingest_directory(folder, db)

    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 5), 5)
        assert [(e["type"], e["code"]) for e in events] == [("new_arrival", "d")]
        history = prices.product_history("a")
        assert [row["price"] for row in history["price"]] == [100, None, 120, None, 120]
        assert [row["stock_status"] for row in history["stock"]] == [
            "inStock", "unknown", "outOfStock", None, "inStock",
        ]
        items = {row["code"]: row for row in prices.all_products()}
        assert items["b"]["listed"] is True
        assert items["b"]["last_seen_date"] == "2026-12-02"


def test_disappearance_uses_two_dates_and_incomplete_sightings_reset(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    baseline = snapshot(folder, 1, product("a"), product("b"))
    snapshot(folder, 2, hour=12)
    snapshot(folder, 2, hour=13)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert all(row["listed"] for row in prices.all_products())
        assert prices.recent_events(date(2026, 12, 2), 2) == []

    snapshot(folder, 3, product("b"), hour=11, complete=False)
    fourth = snapshot(folder, 3, hour=12)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        a, b = prices.all_products()
        assert (a["listed"], a["last_seen_run"]) == (False, baseline)
        assert (b["listed"], b["last_seen_date"]) == (True, "2026-12-03")
        assert prices.product_history("a")["price"][0]["to_run"] == baseline
        [gone] = prices.recent_events(date(2026, 12, 3), 3)
        assert (gone["type"], gone["code"], gone["run_id"]) == ("disappeared", "a", fourth)

    snapshot(folder, 4, product("a"), hour=11, complete=False)
    snapshot(folder, 4, product("a"), hour=12)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert [(e["type"], e["code"]) for e in prices.recent_events(date(2026, 12, 4), 1)] == [
            ("disappeared", "b"), ("reappeared", "a"),
        ]
        a, b = prices.all_products()
        assert a["first_seen_run"] == baseline and a["listed"] is True
        assert b["listed"] is False and b["last_seen_date"] == "2026-12-03"


def test_dated_intervals_and_promotion_only_change(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    first = snapshot(folder, 1, product("a", average_rating=4.5, review_count=10))
    next_day = snapshot(
        folder, 2, product("a", average_rating=4.5, review_count=10), hour=11,
    )
    last_on_day = snapshot(
        folder, 2, product(
            "a", discount_amount=20, promo_start="2026-12-02T12:00:00+08:00",
            promo_end="2026-12-04T10:00:00+08:00", average_rating=4.5, review_count=11,
            purchasable=False, name="新名稱",
        ),
        hour=12,
    )
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        histories = prices.product_history("a")
        price1, price2 = histories["price"]
        assert (price1["from_run"], price1["to_run"]) == (first, next_day)
        assert (price1["from_date"], price1["to_date"]) == ("2026-12-01", "2026-12-02")
        assert (price2["from_date"], price2["to_date"]) == ("2026-12-02", "2026-12-02")
        assert price1["price"] == price2["price"] == 100
        assert price2["from_run"] == price2["to_run"] == last_on_day
        assert price2["discount_amount"] == 20
        assert price2["promo_start"] == "2026-12-02T12:00:00+08:00"
        assert [row["purchasable"] for row in histories["stock"]] == [True, False]
        assert [row["review_count"] for row in histories["rating"]] == [10, 11]
        assert prices.recent_events(date(2026, 12, 2), 2) == []
        assert prices.product_history("missing") == {"price": [], "stock": [], "rating": []}
        [latest] = prices.all_products()
        assert (latest["name"], latest["average_rating"], latest["review_count"]) == ("新名稱", 4.5, 11)


def test_all_time_lows_include_return_to_an_earlier_low(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a", price=80), product("b"), product("c", price=None), product("d"))
    snapshot(folder, 2, product("a", price=110), product("b"), product("c"), product("d", price=80))
    snapshot(folder, 3, product("a", price=80), product("b"), product("c"), product("d", price=90))
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert [row["code"] for row in prices.current_all_time_lows()] == ["a"]
        a, b, c, d = prices.all_products()
        assert (a["low_price"], a["low_date"], a["high_price"], a["high_date"]) == (
            80, "2026-12-01", 110, "2026-12-02",
        )
        assert b["low_date"] == b["high_date"] == "2026-12-01"
        assert c["low_date"] == c["high_date"] == "2026-12-02"
        assert (d["low_price"], d["price"]) == (80, 90)


def test_same_day_last_interval_keeps_unpublished_price(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    snapshot(folder, 2, product("a", price=80), hour=11)
    closing_run = snapshot(folder, 2, product("a", price=None), hour=14)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        day = "2026-12-02"
        intervals = prices.product_history("a")["price"]
        observed = [row for row in intervals if row["from_date"] <= day <= row["to_date"]]
        assert [row["price"] for row in observed] == [80, None]
        assert observed[-1]["to_run"] == closing_run
        assert prices.all_products()[0]["price"] is None
        assert prices.current_all_time_lows() == []


def test_promotions_use_current_state_and_taipei_date(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("expired", promo_end="2026-12-02T15:59:00+00:00"),
             product("removed", promo_end="2026-12-03T00:00:00+08:00"))
    snapshot(folder, 2,
             product("expired", promo_end="2026-12-02T15:59:00+00:00"),
             product("removed", promo_end=None),
             product("today", promo_end="2026-12-02T16:00:00+00:00"),
             product("gone", promo_end="2026-12-04T10:00:00+08:00"),
             product("tomorrow", promo_end="2026-12-04T05:00:00+08:00"))
    snapshot(folder, 3, product("today", promo_end="2026-12-02T16:00:00+00:00"),
             product("tomorrow", promo_end="2026-12-04T05:00:00+08:00"))
    snapshot(folder, 4, product("today", promo_end="2026-12-02T16:00:00+00:00"),
             product("tomorrow", promo_end="2026-12-04T05:00:00+08:00"))
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert [p["code"] for p in prices.promotions_ending(date(2026, 12, 3), 0)] == ["today"]
        assert [p["code"] for p in prices.promotions_ending(date(2026, 12, 3), 1)] == [
            "today", "tomorrow",
        ]


def test_skips_invalid_pairs_without_losing_other_runs(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    unfinished = snapshot(folder, 1, product("unfinished"))
    (folder / f"{unfinished}.run.json").unlink()
    broken_meta = snapshot(folder, 2, product("broken_meta"))
    (folder / f"{broken_meta}.run.json").write_text("{", encoding="utf-8")
    missing_field = snapshot(folder, 3, product("missing_field"))
    metadata = folder / f"{missing_field}.run.json"
    values = json.loads(metadata.read_text(encoding="utf-8"))
    del values["complete"]
    metadata.write_text(json.dumps(values), encoding="utf-8")
    corrupt = snapshot(folder, 4, product("corrupt"))
    gzip_path = folder / f"{corrupt}.jsonl.gz"
    gzip_path.write_bytes(gzip_path.read_bytes()[:-8])
    mismatch = snapshot(folder, 5, product("mismatch"), unique_products=2)
    duplicate = snapshot(folder, 6, product("duplicate"), product("duplicate"))
    no_data = snapshot(folder, 7, product("no_data"))
    (folder / f"{no_data}.jsonl.gz").unlink()
    malformed = snapshot(folder, 8, product("bad", price="not a number"))
    empty = snapshot(folder, 9)
    (folder / f"{empty}.jsonl.gz").write_bytes(b"")
    valid = snapshot(folder, 10, product("valid"))
    (folder / ".hidden.jsonl.gz").write_bytes(b"hidden")
    (folder / ".hidden.run.json").write_bytes(b"hidden")
    result = ingest_directory(folder, db)
    assert result.ingested == 1
    assert len(result.skipped) == 9
    for run_id, error in [
        (unfinished, "缺少 .run.json 完成標記"),
        (broken_meta, "無法讀取"),
        (missing_field, "缺少欄位 complete"),
        (corrupt, "無法讀取 .jsonl.gz 快照"),
        (mismatch, "快照有 1 行，unique_products 為 2"),
        (duplicate, "重複商品 code duplicate"),
        (no_data, "缺少 .jsonl.gz 快照"),
        (malformed, "price 欄位格式不符"),
        (empty, ".jsonl.gz 快照為空檔案"),
    ]:
        assert any(message.startswith(f"略過 {run_id}：") and error in message for message in result.skipped)
    assert [r[1] for r in database_content(db)["runs"]] == [valid]
    with PriceDB(db) as prices:
        assert [row["code"] for row in prices.all_products()] == ["valid"]


def test_ingest_rolls_back_entire_run_on_sql_error(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    ingest_directory(folder, db)
    snapshot(folder, 2, product("a", price=80), product("z"))
    before = database_content(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("""
            CREATE TRIGGER fail_rating BEFORE INSERT ON rating_history
            WHEN NEW.code = 'z' BEGIN SELECT RAISE(ABORT, 'test write failure'); END
        """)
        conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="^test write failure$"):
        ingest_directory(folder, db)
    assert database_content(db) == before
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DROP TRIGGER fail_rating")
        conn.commit()
    assert ingest_directory(folder, db).ingested == 1


def test_older_run_is_refused_until_rebuild(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    newer = snapshot(folder, 2, product("a", price=90))
    ingest_directory(folder, db)
    older = snapshot(folder, 1, product("a", price=100))
    snapshot(folder, 3, product("a", price=80))
    result = ingest_directory(folder, db)
    assert (result.ingested, result.unchanged) == (1, 1)
    assert result.refused == [f"拒絕 {older}：早於最新入庫批次，請執行 db-rebuild 重建。"]
    assert database_content(db)["runs"][0][1] == newer
    assert rebuild_database(folder, db).ingested == 3
    with PriceDB(db) as prices:
        assert [r["price"] for r in prices.product_history("a")["price"]] == [100, 90, 80]


def test_run_order_and_dates_use_timestamp_and_taipei_timezone(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    later = snapshot(folder, 1, product("a", price=90), started_at="2026-12-02T01:00:00+08:00")
    earlier = snapshot(folder, 2, product("a", price=100), started_at="2026-12-01T15:00:00+00:00")
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        [item] = prices.all_products()
        assert (item["first_seen_run"], item["first_seen_date"]) == (earlier, "2026-12-01")
        assert (item["last_seen_run"], item["last_seen_date"]) == (later, "2026-12-02")
        [event] = prices.recent_events(date(2026, 12, 2), 1)
        assert event["type"] == "price_drop"


def test_rebuild_matches_incremental_and_preserves_old_db_on_failure(tmp_path):
    folder, incremental, rebuilt = tmp_path / "snapshots", tmp_path / "inc.db", tmp_path / "new.db"
    snapshot(folder, 1, product("a"), product("b"))
    ingest_directory(folder, incremental)
    snapshot(folder, 2, product("a", price=70))
    snapshot(folder, 3, complete=False)
    snapshot(folder, 4, product("a", price=None))
    snapshot(folder, 5, product("b", average_rating=3.5, review_count=1))
    ingest_directory(folder, incremental)
    assert rebuild_database(folder, rebuilt).ingested == 5
    assert database_content(rebuilt) == database_content(incremental)

    original = rebuilt.read_bytes()
    invalid = snapshot(folder, 6, product("bad"), unique_products=2)
    snapshot(folder, 7, product("a", price=35))
    with pytest.raises(PriceDBError, match=f"略過 {invalid}：快照有 1 行，unique_products 為 2"):
        rebuild_database(folder, rebuilt)
    assert rebuilt.read_bytes() == original
    assert list(tmp_path.glob(".new.db.*")) == []


def test_legacy_database_is_untouched_by_price_db_commands(tmp_path):
    folder, legacy = tmp_path / "snapshots", tmp_path / "costco.db"
    snapshot(folder, 1, product("a"))
    with closing(sqlite3.connect(legacy)) as conn:
        conn.execute("CREATE TABLE legacy_data (value)")
    original = legacy.read_bytes()
    for command in (ingest_directory, rebuild_database):
        with pytest.raises(PriceDBError, match="無法使用此價格資料庫"):
            command(folder, legacy)
        assert legacy.read_bytes() == original


def test_new_cli_uses_its_own_database_by_default_and_lists_events(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "data" / "snapshots"
    snapshot(folder, 1, product("a"))
    snapshot(folder, 2, product("a", price=75))
    main(["db-ingest"])
    assert "匯入 2 批" in capsys.readouterr().out
    assert (tmp_path / "data" / "prices.db").is_file()
    assert not (tmp_path / "data" / "costco.db").exists()

    alternate = tmp_path / "alt.db"
    main(["--db", str(alternate), "db-rebuild", "--snapshots", str(folder)])
    assert "重建完成，匯入 2 批。" in capsys.readouterr().out
    main(["db-events", "--db", str(alternate), "--days", "1", "--date", "2026-12-02", "--type", "price_drop"])
    assert "2026-12-02 降價 a 商品 a（100.0 → 75.0）" in capsys.readouterr().out
