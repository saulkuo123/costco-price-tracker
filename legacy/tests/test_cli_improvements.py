from argparse import Namespace
from datetime import datetime

from costco_tracker_legacy.cli import _cmd_latest, build_parser
from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.storage import SQLiteStore


def test_schedule_parser_supports_run_once() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "schedule",
            "--category-url",
            "https://www.costco.com.tw/search?q=%3Arelevance%3Acategory%3A90206",
            "--run-once",
        ]
    )
    assert args.run_once is True


def test_schedule_parser_supports_until_next_run() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "schedule",
            "--category-url",
            "https://www.costco.com.tw/search?q=%3Arelevance%3Acategory%3A90206",
            "--until-next-run",
        ]
    )
    assert args.until_next_run is True


def test_new_feature_commands_parse() -> None:
    parser = build_parser()
    parser.parse_args(["historical-low"])
    parser.parse_args(["unit-price"])
    parser.parse_args(["promo-window"])
    parser.parse_args(["price-forecast"])
    parser.parse_args(["forecast-backtest"])
    parser.parse_args(["category-seasonality"])
    parser.parse_args(["keyword-performance"])
    parser.parse_args(["schema-drift-guard", "--path", "raw"])
    parser.parse_args(["backfill", "--path", "raw", "--auto-days", "30"])
    parser.parse_args(["dashboard-v2"])
    parser.parse_args(["alert-cooldown", "list"])


def test_latest_no_data_prints_samples(tmp_path, capsys) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    parser = build_parser()
    try:
        store.save_snapshots(
            [
                ProductSnapshot(
                    name="Coffee Bean",
                    sku="30001",
                    price=100.0,
                    category="咖啡",
                    product_url="https://www.costco.com.tw/p/30001",
                    image_url=None,
                    crawled_at=datetime(2026, 3, 19, 8, 0, 0),
                    brand="BrandA",
                    is_available=True,
                    currency="TWD",
                )
            ]
        )
        _cmd_latest(store, parser, Namespace(sku="99999", url=None))
        out = capsys.readouterr().out
        assert "No data found for: 99999" in out
        assert "Current indexed products: 1" in out
        assert "sample sku=30001" in out
    finally:
        store.close()
