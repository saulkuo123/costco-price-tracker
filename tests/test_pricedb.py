from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from threading import Event

import pytest

from costco_tracker import pricedb
from costco_tracker.cli import main
from costco_tracker.pricedb import (
    PriceDB,
    PriceDBError,
    ingest_directory,
    rebuild_database,
)

_TABLES = (
    "runs", "products", "price_history", "stock_history", "rating_history", "events",
    "mass_absence_candidates", "mass_absence_approvals", "baseline_absence_candidates",
)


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


def filler(count: int) -> list[dict]:
    return [product(f"filler-{index:03d}") for index in range(count)]


def cli_status(*args: str) -> int:
    try:
        main(list(args))
    except SystemExit as exc:
        return exc.code
    return 0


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
        assert conn.execute("PRAGMA user_version").fetchone() == (5,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_events_and_explicit_date_range(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    second = snapshot(folder, 2, product("a", price=70.0, stock_status="outOfStock"), product("b"))
    third = snapshot(folder, 3, product("a", price=100.0, stock_status="inStock"), product("b"))
    assert ingest_directory(folder, db).ingested == 3

    with PriceDB(db) as prices:
        previous = prices.recent_events(date(2026, 12, 2), 2)
        assert {(e["type"], e["run_id"], e["old_value"], e["new_value"]) for e in previous} == {
            ("price_drop", second, 100.0, 70.0),
            ("out_of_stock", second, "inStock", "outOfStock"),
            ("new_arrival", second, None, None),
        }
        latest = prices.recent_events(date(2026, 12, 3), 1)
        assert {(e["type"], e["run_id"], e["old_value"], e["new_value"]) for e in latest} == {
            ("price_rise", third, 70.0, 100.0),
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
    background = filler(100)
    baseline = snapshot(folder, 1, product("a"), product("b"), *background)
    snapshot(folder, 2, *background, hour=12)
    snapshot(folder, 2, *background, hour=13)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert all(row["listed"] for row in prices.all_products())
        assert prices.recent_events(date(2026, 12, 2), 2) == []

    snapshot(folder, 3, product("b"), hour=11, complete=False)
    fourth = snapshot(folder, 3, *background, hour=12)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        a, b, *_ = prices.all_products()
        assert (a["listed"], a["last_seen_run"]) == (False, baseline)
        assert (b["listed"], b["last_seen_date"]) == (True, "2026-12-03")
        assert prices.product_history("a")["price"][0]["to_run"] == baseline
        [gone] = prices.recent_events(date(2026, 12, 3), 3)
        assert (gone["type"], gone["code"], gone["run_id"]) == ("disappeared", "a", fourth)

    snapshot(folder, 4, product("a"), hour=11, complete=False)
    snapshot(folder, 4, product("a"), *background, hour=12)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert [(e["type"], e["code"]) for e in prices.recent_events(date(2026, 12, 4), 1)] == [
            ("disappeared", "b"), ("reappeared", "a"),
        ]
        a, b, *_ = prices.all_products()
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
    background = filler(150)
    snapshot(folder, 1, product("expired", promo_end="2026-12-02T15:59:00+00:00"),
             product("removed", promo_end="2026-12-03T00:00:00+08:00"), *background)
    snapshot(folder, 2,
             product("expired", promo_end="2026-12-02T15:59:00+00:00"),
             product("removed", promo_end=None),
             product("today", promo_end="2026-12-02T16:00:00+00:00"),
             product("gone", promo_end="2026-12-04T10:00:00+08:00"),
             product("tomorrow", promo_end="2026-12-04T05:00:00+08:00"), *background)
    snapshot(folder, 3, product("today", promo_end="2026-12-02T16:00:00+00:00"),
             product("tomorrow", promo_end="2026-12-04T05:00:00+08:00"), *background)
    snapshot(folder, 4, product("today", promo_end="2026-12-02T16:00:00+00:00"),
             product("tomorrow", promo_end="2026-12-04T05:00:00+08:00"), *background)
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
    malformed = snapshot(folder, 8, ["bad"])
    empty = snapshot(folder, 9)
    (folder / f"{empty}.jsonl.gz").write_bytes(b"")
    valid = snapshot(folder, 10, product("valid"))
    (folder / ".hidden.jsonl.gz").write_bytes(b"hidden")
    (folder / ".hidden.run.json").write_bytes(b"hidden")
    result = ingest_directory(folder, db)
    assert result.ingested == 1
    assert len(result.skipped) == 8
    for run_id, error in [
        (broken_meta, "無法讀取"),
        (missing_field, "缺少欄位 complete"),
        (corrupt, "無法讀取 .jsonl.gz 快照"),
        (mismatch, "快照有 1 行，unique_products 為 2"),
        (duplicate, "重複商品 code duplicate"),
        (no_data, "缺少 .jsonl.gz 快照"),
        (malformed, "商品必須有非空的 code 字串"),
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


def test_ingest_nulls_bad_fields_reports_count_and_uses_sightings(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    background = filler(50)
    snapshot(folder, 1, product("missing"), *background)
    snapshot(folder, 2, *background)
    bad = snapshot(
        folder, 3, product("seen", price="bad", base_price=0, price_per_unit=-1,
                           review_count=-3, promo_start="bad date", category_path="bad"),
        product("zero", price=0, name="Zero"),
        product("missing", price=-2, stock_status="inStock"), *background,
    )
    snapshot(folder, 4, *background)
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 3
    out, err = capsys.readouterr()
    assert "3 件商品、8 個欄位" in out
    assert bad in err and "price、base_price、price_per_unit" in err
    with PriceDB(db) as prices:
        by_code = {item["code"]: item for item in prices.all_products()}
        seen = by_code["seen"]
        assert all(seen[key] is None for key in (
            "price", "base_price", "price_per_unit", "review_count", "promo_start", "category_path",
        ))
        assert by_code["zero"]["name"] == "Zero" and by_code["zero"]["price"] is None
        assert by_code["missing"]["listed"] and by_code["missing"]["last_seen_run"] == bad
        assert prices.recent_events(date(2026, 12, 4), 4, "disappeared") == []
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT complete, absence_usable, absence_reason, invalid_products, invalid_fields "
            "FROM runs WHERE run_id = ?", (bad,),
        ).fetchone() == (1, 1, None, 3, 8)


def test_cli_skips_refusals_and_operational_errors_have_distinct_status(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 2, product("a"))
    invalid = snapshot(folder, 3, product("x"), unique_products=2)
    args = ("--db", str(db), "--snapshots", str(folder))
    assert cli_status("db-ingest", *args) == 2
    out, err = capsys.readouterr()
    assert "略過 1 批" in out and invalid in err
    older = snapshot(folder, 1, product("old"))
    assert cli_status("db-ingest", *args) == 2
    out, err = capsys.readouterr()
    assert "拒絕 1 批" in out and older in err
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder / "missing")) == 1
    assert "價格資料庫處理失敗" in capsys.readouterr().err


def test_unfinished_pair_is_silent_and_rebuild_allow_skipped_is_explicit(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    unfinished = snapshot(folder, 2, product("unfinished"))
    (folder / f"{unfinished}.run.json").unlink()
    args = ("--db", str(db), "--snapshots", str(folder))
    assert cli_status("db-ingest", *args) == 0
    assert cli_status("db-rebuild", *args) == 0
    assert unfinished not in "".join(capsys.readouterr())

    old = db.read_bytes()
    invalid = snapshot(folder, 3, product("bad"), unique_products=2)
    valid = snapshot(folder, 4, product("valid"))
    assert cli_status("db-rebuild", *args) == 2
    out, err = capsys.readouterr()
    assert "重建未發布" in out and "略過 1 批" in out and invalid in err
    assert db.read_bytes() == old
    assert cli_status("db-rebuild", *args, "--allow-skipped") == 2
    out, err = capsys.readouterr()
    assert "重建完成" in out and "略過 1 批" in out and invalid in err
    assert [row[1] for row in database_content(db)["runs"]] == ["20261201T120000", valid]


def test_rebuild_refuses_to_drop_old_run_ids_without_force(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    earlier = snapshot(folder, 1, product("a"))
    later = snapshot(folder, 3, product("a", price=90))
    ingest_directory(folder, db)
    (folder / f"{earlier}.run.json").unlink()
    old = db.read_bytes()
    args = ("--db", str(db), "--snapshots", str(folder))
    assert cli_status("db-rebuild", *args) == 2
    out, err = capsys.readouterr()
    assert "重建未發布" in out and "原資料庫有 1 批" in err and earlier in err
    assert db.read_bytes() == old
    assert cli_status("db-rebuild", *args, "--force") == 0
    assert [row[1] for row in database_content(db)["runs"]] == [later]


def test_rebuild_recovers_other_schema_versions_and_recognizable_corruption(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    ingest_directory(folder, db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA user_version = 999")
    assert rebuild_database(folder, db).ingested == 1
    with PriceDB(db) as prices:
        assert prices.all_products()[0]["name"] == "商品 a"

    db.write_bytes(db.read_bytes()[:84])
    assert rebuild_database(folder, db).ingested == 1
    with PriceDB(db) as prices:
        assert prices.all_products()[0]["code"] == "a"

    original = b"This is not a SQLite database."
    db.write_bytes(original)
    assert cli_status("db-rebuild", "--db", str(db), "--snapshots", str(folder), "--force") == 1
    assert "SQLite" in capsys.readouterr().err
    assert db.read_bytes() == original


def killed_writer(db: Path) -> Path:
    command = (
        "import os, sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1])\n"
        "conn.execute('PRAGMA cache_size = 1')\n"
        "conn.execute('BEGIN IMMEDIATE')\n"
        "conn.execute(\"UPDATE products SET name = 'uncommitted' || hex(zeroblob(4000))\")\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", command, str(db)], check=True)
    journal = db.with_name(db.name + "-journal")
    assert journal.read_bytes().startswith(bytes.fromhex("d9d505f920a163d7"))
    return journal


def test_hot_journal_reader_diagnosis_and_rebuild_recovery(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, *filler(50))
    ingest_directory(folder, db)
    journal = killed_writer(db)
    try:
        with PriceDB(db) as prices:
            assert prices.all_products()[0]["name"] == "商品 filler-000"
    except PriceDBError as exc:
        assert "db-ingest" in str(exc)
    assert ingest_directory(folder, db).unchanged == 1
    assert not journal.exists()
    journal = killed_writer(db)
    assert rebuild_database(folder, db).ingested == 1
    assert not journal.exists()
    with PriceDB(db) as prices:
        assert prices.all_products()[0]["name"] == "商品 filler-000"


def test_rebuild_sidecars_quarantined_and_restored_if_publication_fails(tmp_path, monkeypatch):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    ingest_directory(folder, db)
    snapshot(folder, 2, product("a", price=85))
    original = db.read_bytes()
    sidecars = [db.with_name(db.name + suffix) for suffix in ("-journal", "-wal", "-shm")]
    replace = os.replace
    existing_runs = pricedb._existing_runs

    def leave_stale_sidecars(db, result, *, force):
        runs = existing_runs(db, result, force=force)
        for sidecar in sidecars:
            sidecar.write_bytes(b"stale")
        return runs

    def fail_publish(source, target):
        if Path(target) == db:
            assert all(not path.exists() for path in sidecars)
            raise OSError("test publication failure")
        replace(source, target)

    # SQLite may remove stale files during inspection. Leave them after that
    # step to exercise the fallback quarantine and rollback paths explicitly.
    monkeypatch.setattr(pricedb, "_existing_runs", leave_stale_sidecars)
    with monkeypatch.context() as patch:
        patch.setattr(pricedb.os, "replace", fail_publish)
        with pytest.raises(OSError, match="test publication failure"):
            rebuild_database(folder, db)
    assert db.read_bytes() == original
    assert all(path.read_bytes() == b"stale" for path in sidecars)
    assert rebuild_database(folder, db).ingested == 2
    assert all(not path.exists() for path in sidecars)


def test_rebuild_history_guard_reads_committed_runs_from_wal(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    ingest_directory(folder, db)
    command = (
        "import os, sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1])\n"
        "assert conn.execute('PRAGMA journal_mode = WAL').fetchone() == ('wal',)\n"
        "conn.execute('UPDATE runs SET run_id = ?', ('committed-in-wal',))\n"
        "conn.commit()\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", command, str(db)], check=True)
    wal = db.with_name(db.name + "-wal")
    assert wal.stat().st_size > 32
    with pytest.raises(PriceDBError, match="原資料庫有 1 批不在本次快照：committed-in-wal"):
        rebuild_database(folder, db)
    assert database_content(db)["runs"][0][1] == "committed-in-wal"
    assert rebuild_database(folder, db, force=True).ingested == 1
    assert not wal.exists()


def test_absence_requires_all_three_quality_checks(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    background = filler(100)
    first = snapshot(folder, 1, *background)
    total_mismatch = snapshot(folder, 2, *background, total_results=101)
    shrunk = snapshot(folder, 3, *background[:96])
    first_missing = snapshot(folder, 4, *background[:97])
    confirmed = snapshot(folder, 5, *background[:98])
    intermediate = snapshot(folder, 6, *background[:96])
    held = snapshot(folder, 7, *background[:96])

    ingest_directory(folder, db)
    with closing(sqlite3.connect(db)) as conn:
        results = dict((row[0], row[1:]) for row in conn.execute(
            """SELECT run_id, absence_usable, absence_reason, previous_absence_unique_products,
                      listed_products, newly_missing_products FROM runs"""
        ))
    assert results == {
        first: (1, None, None, 0, 0),
        total_mismatch: (0, "below_total_results", 100, 100, 0),
        shrunk: (0, "below_previous_size", 100, 100, 4),
        first_missing: (1, None, 100, 100, 3),
        confirmed: (1, None, 97, 100, 0),
        intermediate: (1, None, 98, 98, 2),
        held: (0, "mass_absence_held", 96, 98, 0),
    }
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 7), 7, "disappeared")
        assert [(event["run_id"], event["code"]) for event in events] == [
            (confirmed, "filler-098"), (confirmed, "filler-099"),
        ]


def test_reappearance_splits_unchanged_histories_and_exposes_last_sighting(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    background = filler(50)
    first = snapshot(folder, 1, product("a", price=100), *background)
    last = snapshot(folder, 2, product("a", price=80), *background)
    snapshot(folder, 3, *background)
    snapshot(folder, 4, *background)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        assert ["a"] == [row["code"] for row in prices.all_products() if not row["listed"]]
        assert prices.current_all_time_lows() == []
        [gone] = prices.recent_events(date(2026, 12, 4), 1, "disappeared")
        assert gone["last_seen_run"] == last
        assert gone["last_seen_date"] == "2026-12-02"

    again = snapshot(folder, 5, product("a", price=80), *background)
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        histories = prices.product_history("a")
        for state, rows in histories.items():
            assert [(row["from_run"], row["to_run"]) for row in rows[-2:]] == [
                (last if state == "price" else first, last), (again, again),
            ]
        assert [row["code"] for row in prices.current_all_time_lows()] == ["a"]
        [gone] = prices.recent_events(date(2026, 12, 5), 2, "disappeared")
        assert gone["last_seen_run"] == last


def test_taipei_midnight_and_promotion_start_filter(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(
        folder, 1,
        product("future", promo_start="2026-12-02T16:00:00Z", promo_end="2026-12-03T16:00:00Z"),
        product("started", promo_start="2026-12-02T15:59:59Z", promo_end="2026-12-03T16:00:00Z"),
        product("unknown", promo_end="2026-12-03T16:00:00Z"),
        started_at="2026-12-01T16:00:00Z",
    )
    ingest_directory(folder, db)
    with PriceDB(db) as prices:
        products = {row["code"]: row for row in prices.all_products()}
        assert {row["first_seen_date"] for row in products.values()} == {"2026-12-02"}
        assert products["future"]["promo_start_date"] == "2026-12-03"
        assert [row["code"] for row in prices.promotions_ending(date(2026, 12, 2), 2)] == [
            "started", "unknown",
        ]
        assert [row["code"] for row in prices.promotions_ending(date(2026, 12, 3), 1)] == [
            "future", "started", "unknown",
        ]


def test_rebuild_mode_stale_temp_cleanup_and_atomic_replace(tmp_path, monkeypatch):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    first = snapshot(folder, 1, product("a"))
    ingest_directory(folder, db)
    original = db.read_bytes()
    snapshot(folder, 2, product("a", price=80))
    stale = db.with_name(f".{db.name}.stale.tmp")
    active = db.with_name(f".{db.name}.recent.tmp")
    unrelated = db.with_name(".unrelated.db.stale.tmp")
    for path in (stale, active, unrelated):
        path.touch()
    old_time = time.time() - 3601
    for path in (stale, unrelated):
        os.utime(path, (old_time, old_time))
    replace = os.replace
    replaced = []

    def inspect_replace(source, target):
        if Path(target) == db:
            assert not stale.exists()
            assert Path(source).parent == db.parent
            assert db.read_bytes() == original
            assert database_content(Path(source))["runs"][0][1] == first
            assert len(database_content(Path(source))["runs"]) == 2
            replaced.append(target)
        replace(source, target)

    monkeypatch.setattr(pricedb.os, "replace", inspect_replace)
    with db.open("rb") as old_handle:
        rebuild_database(folder, db)
        assert old_handle.read() == original
    assert replaced == [db]
    assert db.stat().st_mode & 0o777 == 0o644
    assert active.exists() and unrelated.exists()


def test_rebuild_validates_every_pair_before_first_sql_run(tmp_path, monkeypatch):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    first = snapshot(folder, 1, product("a"))
    bad = snapshot(folder, 2, product("bad"), unique_products=2)
    third = snapshot(folder, 3, product("z"))
    read_products, ingest_run = pricedb._read_products, pricedb._ingest_run
    checked, ingested = set(), []

    def track_validation(folder, run):
        checked.add(run.run_id)
        return read_products(folder, run)

    def check_before_ingest(conn, run, records):
        assert checked == {first, bad, third}
        ingested.append(run.run_id)
        return ingest_run(conn, run, records)

    monkeypatch.setattr(pricedb, "_read_products", track_validation)
    monkeypatch.setattr(pricedb, "_ingest_run", check_before_ingest)
    with pytest.raises(PriceDBError):
        rebuild_database(folder, db)
    assert checked == {first, bad, third}
    assert not ingested and not db.exists()


def test_directory_lock_serializes_two_writers(tmp_path, monkeypatch):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    started, release, second_started = Event(), Event(), Event()
    ingest_run = pricedb._ingest_run

    def pause_first(conn, run, records):
        if not started.is_set():
            started.set()
            assert release.wait(5)
        return ingest_run(conn, run, records)

    def second_writer():
        second_started.set()
        return ingest_directory(folder, db)

    monkeypatch.setattr(pricedb, "_ingest_run", pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ingest_directory, folder, db)
        try:
            assert started.wait(5)
            second = pool.submit(second_writer)
            assert second_started.wait(5)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.1)
        finally:
            release.set()
        assert first.result(timeout=5).ingested == 1
        assert second.result(timeout=5).unchanged == 1


@pytest.mark.parametrize(("delisted", "statuses", "message"), [
    (250, [0, 0, 3, 3], "仍有 250 件商品暫緩下架"),
    (350, [0, 3, 3, 3], "前一完整批次商品數的 97%"),
])
def test_large_catalog_clearance_publishes_only_after_approval(tmp_path, capsys, delisted, statuses, message):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(10_000)
    run_ids = {}
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    for day, expected in enumerate(statuses, 1):
        remaining = catalog if day == 1 else catalog[delisted:]
        run_ids[day] = snapshot(folder, day, *remaining)
        assert cli_status(*args) == expected
        output = capsys.readouterr()
        if expected == 3:
            pending_runs = 2 if delisted == 250 and day == 4 else 1
            assert f"缺席延後 {pending_runs} 批" in output.out
            assert message in output.err
        with PriceDB(db) as prices:
            gone = prices.recent_events(date(2026, 12, day), 1, "disappeared")
        assert gone == []
    approved = run_ids[3] if delisted == 250 else run_ids[2]
    assert cli_status(*args, "--accept-mass-absence", approved) == 0
    snapshot(folder, 5, *catalog[delisted:])
    assert cli_status(*args) == 0
    with PriceDB(db) as prices:
        gone = prices.recent_events(date(2026, 12, 5), 5, "disappeared")
    assert {event["run_id"] for event in gone} == {run_ids[3]}
    assert {event["code"] for event in gone} == {item["code"] for item in catalog[:delisted]}


def test_subsequent_waves_hold_all_candidates_without_publishing(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    third = snapshot(folder, 3, *catalog[10:])
    fourth = snapshot(folder, 4, *catalog[10:])
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 3
    assert "缺席延後 2 批" in capsys.readouterr().out
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 4), 4, "disappeared") == []
        assert all(row["listed"] for row in prices.all_products())
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT run_id, held_absence_count FROM runs WHERE absence_reason = 'mass_absence_held' ORDER BY run_no"
        ).fetchall() == [(third, 5), (fourth, 10)]


def test_temporary_catalog_gap_recovers_without_disappeared(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    first_gap = snapshot(folder, 2, *catalog[5:], hour=11)
    snapshot(folder, 2, *catalog[5:], hour=14)
    held = snapshot(folder, 3, *catalog[5:])
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 3
    snapshot(folder, 4, *catalog)
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 0
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 4), 4) == []
        assert all(row["listed"] for row in prices.all_products())
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT absence_reason FROM runs WHERE run_id = ?", (first_gap,),
        ).fetchone() == (None,)
        assert conn.execute(
            "SELECT absence_reason, held_absence_count FROM runs WHERE run_id = ?", (held,),
        ).fetchone() == ("mass_absence_held", 5)


def test_daily_invalid_product_fields_do_not_suspend_other_absences(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    for day in range(1, 5):
        seen = catalog[(day > 1):]
        snapshot(folder, day, *seen[:-1], seen[-1] | {"price": -1})
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 0
    output = capsys.readouterr()
    assert "4 件商品、4 個欄位改存 NULL" in output.out
    with PriceDB(db) as prices:
        [gone] = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert (gone["crawl_date"], gone["code"]) == ("2026-12-03", catalog[0]["code"])
        assert next(row for row in prices.all_products() if row["code"] == catalog[-1]["code"])["listed"]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT absence_usable, invalid_fields FROM runs").fetchall() == [(1, 1)] * 4


def test_steady_daily_delistings_are_confirmed_on_next_qualifying_date(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(500)
    for day in range(1, 6):
        snapshot(folder, day, *catalog[(day - 1) * 5:])
        assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 0
        with PriceDB(db) as prices:
            gone = prices.recent_events(date(2026, 12, day), 1, "disappeared")
        expected = catalog[(day - 3) * 5:(day - 2) * 5] if day > 2 else []
        assert [row["code"] for row in gone] == [item["code"] for item in expected]


def test_complete_run_with_null_total_defers_without_changing_baseline(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(100)
    snapshot(folder, 1, *catalog)
    unknown = snapshot(folder, 2, *catalog[1:], total_results=None)
    first_missing = snapshot(folder, 3, *catalog[1:])
    second_missing = snapshot(folder, 4, *catalog[1:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    assert "回報未提供總數" in capsys.readouterr().err
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT complete, absence_usable, absence_reason FROM runs WHERE run_id = ?", (unknown,),
        ).fetchone() == (1, 0, "below_total_results")
        assert conn.execute(
            "SELECT previous_absence_unique_products FROM runs WHERE run_id = ?", (first_missing,),
        ).fetchone() == (100,)
    with PriceDB(db) as prices:
        [gone] = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert gone["run_id"] == second_missing
    assert cli_status(*args) == 0
    assert "缺席延後 0 批" in capsys.readouterr().out


def test_skipped_batch_status_takes_precedence_over_deferred_absence(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"), total_results=None)
    snapshot(folder, 2, product("b"), unique_products=2)
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 2
    output = capsys.readouterr()
    assert "略過 1 批" in output.out and "缺席延後 1 批" in output.out


def test_open_reader_does_not_block_writer_in_same_thread(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a", price=100))
    ingest_directory(folder, db)
    snapshot(folder, 2, product("a", price=80))
    command = (
        "import sys\n"
        "from costco_tracker.pricedb import PriceDB, ingest_directory, rebuild_database\n"
        "folder, db = sys.argv[1:]\n"
        "with PriceDB(db) as prices:\n"
        "    assert prices.all_products()[0]['price'] == 100\n"
        "    assert ingest_directory(folder, db).ingested == 1\n"
        "    assert prices.all_products()[0]['price'] == 80\n"
        "    assert rebuild_database(folder, db).ingested == 2\n"
    )
    subprocess.run([sys.executable, "-c", command, str(folder), str(db)], check=True, timeout=3)


@pytest.mark.parametrize("command", ["db-ingest", "db-rebuild"])
def test_writer_lock_timeout_returns_operational_error(tmp_path, monkeypatch, capsys, command):
    from fcntl import LOCK_EX, flock

    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    monkeypatch.setattr(pricedb, "_LOCK_TIMEOUT_SECONDS", 0.05, raising=False)
    monkeypatch.setattr(pricedb, "_LOCK_POLL_SECONDS", 0.005, raising=False)
    directory_fd = os.open(tmp_path, os.O_RDONLY)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            flock(directory_fd, LOCK_EX)
            writer = pool.submit(cli_status, command, "--db", str(db), "--snapshots", str(folder))
            assert writer.result(timeout=1) == 1
            assert "等待價格資料庫鎖逾時" in capsys.readouterr().err
            assert not db.exists()
        finally:
            os.close(directory_fd)


def test_foreign_corrupt_sqlite_requires_force(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA application_id = 12345")
        conn.execute("CREATE TABLE foreign_data (value)")
    args = ("db-rebuild", "--db", str(db), "--snapshots", str(folder))
    valid = db.read_bytes()
    assert cli_status(*args, "--force") == 1
    assert "其他有效的 SQLite" in capsys.readouterr().err
    assert db.read_bytes() == valid
    original = valid[:84]
    db.write_bytes(original)
    assert cli_status(*args) == 1
    assert "--force" in capsys.readouterr().err
    assert db.read_bytes() == original
    assert cli_status(*args, "--force") == 0
    assert "原資料庫毀損" in capsys.readouterr().err
    with PriceDB(db) as prices:
        assert prices.all_products()[0]["code"] == "a"


def test_half_catalog_never_moves_the_97_percent_baseline(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    run_ids = {}
    for day in range(1, 8):
        gap = 4 <= day <= 6
        run_ids[day] = snapshot(folder, day, *(catalog[:100] if gap else catalog))
        assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == (3 if gap else 0)
        output = capsys.readouterr()
        if gap:
            assert "97%" in output.err
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 7), 7) == []
        assert all(row["listed"] for row in prices.all_products())
    with closing(sqlite3.connect(db)) as conn:
        for day in range(4, 7):
            assert conn.execute(
                "SELECT absence_usable, absence_reason, previous_absence_unique_products "
                "FROM runs WHERE run_id = ?", (run_ids[day],),
            ).fetchone() == (0, "below_previous_size", 200)


def test_mass_hold_accepts_original_date_excludes_sightings_and_survives_rebuild(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(400)
    first = snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[12:])
    held = snapshot(folder, 3, *catalog[12:])
    args = ("--db", str(db), "--snapshots", str(folder))
    assert cli_status("db-ingest", *args) == 3
    output = capsys.readouterr()
    assert f"db-ingest --accept-mass-absence {held}" in output.err
    assert "12 件" in output.err
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT absence_usable, absence_reason, held_absence_count FROM runs WHERE run_id = ?",
            (held,),
        ).fetchone() == (0, "mass_absence_held", 12)
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 3), 3, "disappeared") == []

    # One initial candidate reappears in an incomplete batch and then vanishes
    # again. Another returns in a qualifying batch. Neither is approved.
    snapshot(folder, 4, catalog[0], complete=False)
    snapshot(folder, 5, *catalog[11:])
    assert cli_status("db-ingest", *args, "--accept-mass-absence", held) == 0
    assert "10 件" in capsys.readouterr().out
    assert cli_status("db-ingest", *args, "--accept-mass-absence", held) == 0
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 5), 5, "disappeared")
        assert [(event["code"], event["run_id"], event["crawl_date"], event["last_seen_run"])
                for event in events] == [
            (row["code"], held, "2026-12-03", first) for row in catalog[1:11]
        ]
        assert prices.recent_events(date(2026, 12, 5), 5, "reappeared") == []
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT absence_usable FROM runs WHERE run_id = ?", (held,)).fetchone() == (1,)
    sixth = snapshot(folder, 6, catalog[1], *catalog[11:])
    assert cli_status("db-ingest", *args) == 0
    with PriceDB(db) as prices:
        [event] = prices.recent_events(date(2026, 12, 6), 1, "reappeared")
        assert (event["run_id"], event["code"]) == (sixth, catalog[1]["code"])
    before = database_content(db)
    assert cli_status("db-rebuild", *args) == 0
    assert database_content(db) == before


def test_mass_hold_resolves_automatically_at_exact_cap(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    held = snapshot(folder, 3, *catalog[5:])
    resolved = snapshot(folder, 4, *catalog[4:])
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder)) == 0
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert [(event["run_id"], event["code"]) for event in events] == [
            (resolved, item["code"]) for item in catalog[:4]
        ]
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder),
                      "--accept-mass-absence", held) == 0
    with PriceDB(db) as prices:
        assert len(prices.recent_events(date(2026, 12, 4), 4, "disappeared")) == 4


def test_acceptance_can_ingest_and_resolve_overlapping_holds_in_same_command(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    held = snapshot(folder, 3, *catalog[5:])
    repeat = snapshot(folder, 4, *catalog[5:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder), "--accept-mass-absence")
    assert cli_status(*args, held) == 0
    output = capsys.readouterr()
    assert "已確認 5 件" in output.out and output.err == ""
    assert cli_status(*args, repeat) == 0
    assert "已確認 0 件" in capsys.readouterr().out
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert len(events) == 5
        assert {event["run_id"] for event in events} == {held}


def test_acceptance_defers_when_an_out_of_order_snapshot_could_have_sightings(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    held = snapshot(folder, 3, *catalog[5:])
    snapshot(folder, 5, *catalog[5:])
    ingest_directory(folder, db)
    snapshot(folder, 4, *catalog)
    assert cli_status("db-ingest", "--db", str(db), "--snapshots", str(folder),
                      "--accept-mass-absence", held) == 2
    assert f"未確認 {held} 的大量下架" in capsys.readouterr().err
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 5), 5, "disappeared") == []


@pytest.mark.parametrize("reader_kind", ["cursor", "transaction"])
def test_ingest_reader_contention_is_bounded_and_rolls_back(tmp_path, reader_kind):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    records = [product(f"sku-{index}", name="a" * 1024) for index in range(2700)]
    snapshot(folder, 1, *records)
    ingest_directory(folder, db)
    snapshot(folder, 2, *(record | {"name": "b" * 1024, "price": 75} for record in records))
    command = """
import sys
from contextlib import closing
from pathlib import Path
from costco_tracker import pricedb
from costco_tracker.cli import main
folder, db, reader_kind = sys.argv[1:]
pricedb._SQLITE_BUSY_TIMEOUT_SECONDS = 0.1
with closing(pricedb._connect(Path(db))) as writer:
    assert writer.execute("PRAGMA cache_spill").fetchone()[0] == 0
pricedb._WRITER_CACHE_KIB = 64
with pricedb.PriceDB(db) as reader:
    if reader_kind == "transaction":
        reader._conn.execute("BEGIN")
        reader._conn.execute("SELECT COUNT(*) FROM products").fetchall()
    else:
        cursor = reader._conn.execute("SELECT name FROM products")
        cursor.fetchone()
    try:
        main(["db-ingest", "--db", db, "--snapshots", folder])
    finally:
        if reader_kind == "cursor":
            cursor.close()
"""
    outcome = subprocess.run(
        [sys.executable, "-c", command, str(folder), str(db), reader_kind],
        capture_output=True, text=True, timeout=3,
    )
    assert outcome.returncode == 1
    assert "等待 SQLite 寫入鎖逾時" in outcome.stderr
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone() == (1,)
        assert conn.execute("SELECT DISTINCT price FROM price_history").fetchall() == [(100.0,)]
    assert ingest_directory(folder, db).ingested == 1


def test_foreign_sqlite_openable_but_failing_quick_check_requires_force(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA application_id = 12345")
        conn.execute("CREATE TABLE foreign_data (value TEXT CHECK (value = 'good'))")
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("INSERT INTO foreign_data VALUES ('invalid')")
        conn.commit()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT value FROM foreign_data").fetchone() == ("invalid",)
        [failure] = conn.execute("PRAGMA quick_check(1)").fetchone()
        assert "CHECK constraint failed" in failure
    original = db.read_bytes()
    args = ("db-rebuild", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 1
    assert "--force" in capsys.readouterr().err
    assert db.read_bytes() == original
    assert cli_status(*args, "--force") == 0


@pytest.mark.parametrize("approve_early", [False, True])
def test_accepting_shrunken_baseline_unblocks_four_percent_clearance(tmp_path, capsys, approve_early):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    first = snapshot(folder, 1, *catalog)
    anchor = snapshot(folder, 2, *catalog[8:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    assert "97%" in capsys.readouterr().err
    if approve_early:
        assert cli_status(*args, "--accept-mass-absence", anchor) == 2
        assert "等下一個台北日期" in capsys.readouterr().err
    confirmed = snapshot(folder, 3, *catalog[8:])
    if not approve_early:
        assert cli_status(*args) == 3
        with PriceDB(db) as prices:
            assert prices.recent_events(date(2026, 12, 3), 3, "disappeared") == []
    assert cli_status(*args, "--accept-mass-absence", anchor) == 0
    output = capsys.readouterr().out
    assert f"{anchor} 為新的缺席基準" in output
    assert "8 件商品下架，事件日期為 2026-12-03" in output
    snapshot(folder, 4, *catalog[8:])
    assert cli_status(*args) == 0
    with PriceDB(db) as prices:
        gone = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert [(e["code"], e["run_id"], e["crawl_date"], e["last_seen_run"]) for e in gone] == [
            (product["code"], confirmed, "2026-12-03", first) for product in catalog[:8]
        ]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT absence_baseline, absence_usable FROM runs WHERE run_id = ?", (anchor,),
        ).fetchone() == (1, 1)


def test_held_gap_stays_visible_and_resolves_when_four_products_return(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    held = snapshot(folder, 3, *catalog[5:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    assert cli_status(*args) == 3
    assert f"{held} 仍有 5 件" in capsys.readouterr().err
    resolved = snapshot(folder, 4, catalog[1], catalog[2], catalog[3], catalog[4], *catalog[5:])
    for day in range(4, 9):
        if day > 4:
            snapshot(folder, day, *catalog[1:])
        assert cli_status(*args) == 0
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 8), 8)
        assert [(e["code"], e["type"], e["run_id"]) for e in events] == [
            (catalog[0]["code"], "disappeared", resolved),
        ]


def test_accept_earlier_hold_alone_releases_later_small_remainder(tmp_path):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(300)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[8:])
    early = snapshot(folder, 3, *catalog[12:])
    late = snapshot(folder, 4, *catalog[12:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    assert cli_status(*args, "--accept-mass-absence", early) == 0
    with PriceDB(db) as prices:
        gone = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert sorted((e["code"], e["run_id"]) for e in gone) == [
            (row["code"], early if index < 8 else late) for index, row in enumerate(catalog[:12])
        ]


@pytest.mark.parametrize("old_database", ["fresh", "corrupt", "forced"])
@pytest.mark.parametrize("kind", ["mass_absence", "baseline"])
def test_approval_ledger_survives_rebuild_without_database_cache(tmp_path, old_database, kind):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    removed = 8 if kind == "baseline" else 5
    snapshot(folder, 1, *catalog)
    second = snapshot(folder, 2, *catalog[removed:])
    third = snapshot(folder, 3, *catalog[removed:])
    args = ("--db", str(db), "--snapshots", str(folder))
    assert cli_status("db-ingest", *args) == 3
    approved = second if kind == "baseline" else third
    for _ in range(2):
        assert cli_status("db-ingest", *args, "--accept-mass-absence", approved) == 0
    ledger = folder / "mass-absence-approvals.jsonl"
    [record] = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert record["run_id"] == approved and record["checkpoint_run_id"] == third
    assert record["kind"] == kind
    assert record["accepted_at"].endswith("+00:00")
    assert ledger.stat().st_mode & 0o777 == 0o644

    snapshot(folder, 4, *catalog[removed-1:])
    assert cli_status("db-ingest", *args) == 0
    with PriceDB(db) as prices:
        before = prices.recent_events(date(2026, 12, 4), 4)
        assert sum(event["type"] == "disappeared" for event in before) == removed
    if old_database == "fresh":
        db.unlink()
        db = tmp_path / "fresh.db"
    elif old_database == "corrupt":
        db.write_bytes(db.read_bytes()[:84])
    else:
        (folder / "20261204T120000.run.json").unlink()
    force_args = ("--force",) if old_database == "forced" else ()
    assert cli_status("db-rebuild", "--db", str(db), "--snapshots", str(folder), *force_args) == 0
    with PriceDB(db) as prices:
        rebuilt = prices.recent_events(date(2026, 12, 4), 4)
        assert rebuilt == ([e for e in before if e["crawl_date"] != "2026-12-04"]
                            if old_database == "forced" else before)


def test_corrupt_approval_ledger_refuses_rebuild_even_with_force(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    snapshot(folder, 1, product("a"))
    ingest_directory(folder, db)
    original = db.read_bytes()
    (folder / "mass-absence-approvals.jsonl").write_text("{bad\n", encoding="utf-8")
    assert cli_status("db-rebuild", "--db", str(db), "--snapshots", str(folder), "--force") == 2
    assert "mass-absence-approvals.jsonl 第 1 行" in capsys.readouterr().err
    assert db.read_bytes() == original


def test_ingest_replays_durable_approval_after_interrupted_cache_commit(tmp_path, monkeypatch, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    held = snapshot(folder, 3, *catalog[5:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    write = pricedb._write_approvals

    def interrupt_after_rename(folder, approvals):
        write(folder, approvals)
        raise OSError("test interruption after approval rename")

    with monkeypatch.context() as patch:
        patch.setattr(pricedb, "_write_approvals", interrupt_after_rename)
        assert cli_status(*args, "--accept-mass-absence", held) == 1
    assert "test interruption after approval rename" in capsys.readouterr().err
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 3), 3, "disappeared") == []

    snapshot(folder, 4, *catalog[4:])
    assert cli_status(*args) == 0
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 4), 4)
        assert len(events) == 6
        assert all(e["run_id"] == held for e in events if e["type"] == "disappeared")
        assert sum(e["type"] == "reappeared" for e in events) == 1
    assert cli_status(*args, "--accept-mass-absence", held) == 0
    assert len((folder / "mass-absence-approvals.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_failed_approval_rename_preserves_existing_ledger_and_rolls_back_cache(tmp_path, monkeypatch, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    first = snapshot(folder, 3, *catalog[5:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args, "--accept-mass-absence", first) == 0
    ledger = folder / "mass-absence-approvals.jsonl"
    original = ledger.read_bytes()
    snapshot(folder, 4, *catalog[10:])
    second = snapshot(folder, 5, *catalog[10:])
    replace = os.replace

    def fail_ledger_rename(source, target):
        if target == ledger:
            raise OSError("test approval rename failure")
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(pricedb.os, "replace", fail_ledger_rename)
        assert cli_status(*args, "--accept-mass-absence", second) == 1
    assert "test approval rename failure" in capsys.readouterr().err
    assert ledger.read_bytes() == original
    assert not list(folder.glob(".mass-absence-approvals.jsonl.*.tmp"))
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 5), 5, "disappeared")
        assert len(events) == 5 and {event["run_id"] for event in events} == {first}
    assert cli_status(*args, "--accept-mass-absence", second) == 0
    [old, new] = ledger.read_bytes().splitlines()
    assert old == original.strip() and json.loads(new)["run_id"] == second


def test_smaller_hold_can_resolve_while_unrelated_wave_remains_held(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(400)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[10:])
    first_hold = snapshot(folder, 3, *catalog[20:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    assert f"{first_hold} 仍有 10 件" in capsys.readouterr().err
    mixed = snapshot(folder, 4, *catalog[1:10], *catalog[20:])
    assert cli_status(*args) == 3
    output = capsys.readouterr()
    assert first_hold not in output.err and f"{mixed} 仍有 10 件" in output.err
    with PriceDB(db) as prices:
        [event] = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert (event["code"], event["run_id"]) == (catalog[0]["code"], mixed)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT absence_usable, absence_reason, held_absence_count FROM runs WHERE run_id = ?", (mixed,),
        ).fetchone() == (1, "mass_absence_held", 10)


def test_approval_of_historical_hold_does_not_unlist_reappeared_product(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[5:])
    shrink = snapshot(folder, 3, *catalog[15:])
    extra = [product(f"new-{index}") for index in range(10)]
    held = snapshot(folder, 4, *catalog[15:], *extra)
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    assert f"{held} 仍有 5 件" in capsys.readouterr().err
    assert cli_status(*args, "--accept-mass-absence", shrink) == 2
    assert "等下一個台北日期" in capsys.readouterr().err
    # This is a valid historical v4 approval. Under the new confirmation
    # policy d4's recovered count will not authorize a new d3 approval.
    folder.joinpath("mass-absence-approvals.jsonl").write_text(
        json.dumps({"run_id": shrink, "checkpoint_run_id": held,
                    "kind": "baseline", "accepted_at": "2026-12-04T04:00:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    assert cli_status(*args) == 0
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT absence_reason, held_absence_count FROM runs WHERE run_id = ?", (held,),
        ).fetchone() == ("mass_absence_held", 5)
    with PriceDB(db) as prices:
        assert (catalog[5]["code"], held) in {
            (event["code"], event["run_id"])
            for event in prices.recent_events(date(2026, 12, 4), 1, "disappeared")
        }
    returned = snapshot(folder, 5, catalog[5], *catalog[15:], *extra)
    assert cli_status(*args, "--accept-mass-absence", held) == 0
    with PriceDB(db) as prices:
        assert next(row for row in prices.all_products() if row["code"] == catalog[5]["code"])["listed"]
    snapshot(folder, 6, catalog[5], *catalog[15:], *extra)
    assert cli_status(*args) == 0
    with PriceDB(db) as prices:
        assert [(e["code"], e["run_id"]) for e in prices.recent_events(date(2026, 12, 6), 6, "reappeared")] == [
            (catalog[5]["code"], returned),
        ]


@pytest.mark.parametrize("later_kind", ["same_day", "incomplete", "inconsistent", "rotating", "recovered"])
def test_baseline_acceptance_refuses_unconfirmed_shrink(tmp_path, capsys, later_kind):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    anchor = snapshot(folder, 2, *catalog[8:])
    if later_kind == "same_day":
        snapshot(folder, 2, *catalog[8:], hour=14)
    if later_kind == "incomplete":
        snapshot(folder, 3, *catalog[8:], complete=False)
    if later_kind == "inconsistent":
        snapshot(folder, 3, *catalog[8:], total_results=193)
    if later_kind == "rotating":
        snapshot(folder, 3, *catalog[:192])
    if later_kind == "recovered":
        snapshot(folder, 3, *catalog[8:])
        snapshot(folder, 4, *catalog)
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args, "--accept-mass-absence", anchor) == 2
    assert "等下一個台北日期的完整快照" in capsys.readouterr().err
    assert not folder.joinpath("mass-absence-approvals.jsonl").exists()
    with PriceDB(db) as prices:
        assert prices.recent_events(date(2026, 12, 4), 4, "disappeared") == []


def test_confirmed_half_catalog_approval_and_recovery_are_visible(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    for day in range(1, 4):
        snapshot(folder, day, *catalog)
    shrink = snapshot(folder, 4, *catalog[100:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args, "--accept-mass-absence", shrink) == 2
    assert "等下一個台北日期" in capsys.readouterr().err
    confirmed = snapshot(folder, 5, *catalog[100:])
    assert cli_status(*args, "--accept-mass-absence", shrink) == 0
    assert "100 件" in (out := capsys.readouterr().out) and "2026-12-05" in out
    snapshot(folder, 6, *catalog[100:])
    assert cli_status(*args) == 0
    snapshot(folder, 7, *catalog)
    assert cli_status(*args) == 0
    assert "100 件商品重新上架" in capsys.readouterr().err
    with PriceDB(db) as prices:
        gone = prices.recent_events(date(2026, 12, 7), 7, "disappeared")
        assert len(gone) == 100 and {event["run_id"] for event in gone} == {confirmed}
        assert len(prices.recent_events(date(2026, 12, 7), 1, "reappeared")) == 100


@pytest.mark.parametrize("known_timestamp", [True, False])
def test_missing_approval_ledger_can_be_restored_from_database(tmp_path, capsys, known_timestamp):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    anchor = snapshot(folder, 2, *catalog[8:])
    snapshot(folder, 3, *catalog[8:])
    args = ("--db", str(db), "--snapshots", str(folder))
    assert cli_status("db-ingest", *args, "--accept-mass-absence", anchor) == 0
    ledger = folder / "mass-absence-approvals.jsonl"
    original = ledger.read_bytes()
    before = database_content(db)
    if not known_timestamp:
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE mass_absence_approvals SET accepted_at = NULL")
            conn.commit()
    ledger.unlink()
    capsys.readouterr()
    assert cli_status("db-ingest", *args) == 2
    output = capsys.readouterr().err
    assert "--restore-approvals-from-db" in output
    preview = json.loads(output.splitlines()[-1])
    expected = json.loads(original)
    assert preview["confirmation_run_id"] == expected["confirmation_run_id"]
    if known_timestamp:
        assert preview == expected
    assert cli_status("db-rebuild", *args) == 2
    assert "--restore-approvals-from-db" in capsys.readouterr().err
    assert cli_status("db-rebuild", *args, "--restore-approvals-from-db") == 0
    output = capsys.readouterr().out
    assert "已從資料庫還原 1 筆核准紀錄" in output
    assert ledger.stat().st_mode & 0o777 == 0o644
    rebuilt = database_content(db)
    if known_timestamp:
        assert ledger.read_bytes() == original
        assert rebuilt == before
    else:
        assert "使用還原時間（UTC）" in output
        restored = json.loads(ledger.read_bytes())
        assert restored["accepted_at"].endswith("+00:00") and restored["accepted_at"] != expected["accepted_at"]
        assert restored | {"accepted_at": expected["accepted_at"]} == expected
        assert rebuilt["events"] == before["events"]


def test_shrunken_streak_recommends_earliest_run_even_when_accepting_later_is_allowed(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    earliest = snapshot(folder, 2, *catalog[8:])
    later = snapshot(folder, 3, *catalog[8:])
    confirming = snapshot(folder, 4, *catalog[8:])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 3
    warnings = capsys.readouterr().err.splitlines()
    assert len(warnings) == 3
    assert all(
        f"建議從本次縮減最早批次開始：db-ingest --accept-mass-absence {earliest}" in warning
        for warning in warnings
    )
    assert cli_status(*args, "--accept-mass-absence", later) == 0
    assert "2026-12-04" in capsys.readouterr().out
    with PriceDB(db) as prices:
        events = prices.recent_events(date(2026, 12, 4), 4, "disappeared")
        assert len(events) == 8 and {event["run_id"] for event in events} == {confirming}


def test_shrink_warning_survives_retry_until_recovery(tmp_path, capsys):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    catalog = filler(200)
    snapshot(folder, 1, *catalog)
    anchor = snapshot(folder, 2, *catalog[:100])
    args = ("db-ingest", "--db", str(db), "--snapshots", str(folder))
    for _ in range(2):
        assert cli_status(*args) == 3
        assert f"--accept-mass-absence {anchor}" in capsys.readouterr().err
    snapshot(folder, 3, *catalog)
    assert cli_status(*args) == 0
    assert cli_status(*args) == 0


@pytest.mark.parametrize("field", ["unique_products", "finished_at"])
def test_replaced_snapshot_requires_force(tmp_path, capsys, field):
    folder, db = tmp_path / "snapshots", tmp_path / "prices.db"
    records = filler(2)
    run_id = snapshot(folder, 1, *records)
    ingest_directory(folder, db)
    old = db.read_bytes()
    if field == "unique_products":
        snapshot(folder, 1, records[0])
    else:
        snapshot(folder, 1, *records, finished_at="2026-12-01T12:05:00+08:00")
    args = ("db-rebuild", "--db", str(db), "--snapshots", str(folder))
    assert cli_status(*args) == 2
    err = capsys.readouterr().err
    assert run_id in err and field in err and "--force" in err
    assert db.read_bytes() == old
    assert cli_status(*args, "--force") == 0
