from datetime import datetime

from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.storage import SQLiteStore


def test_export_latest_prices_json(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        store.save_snapshots(
            [
                ProductSnapshot(
                    name="B Item",
                    sku="10002",
                    price=20.0,
                    category="Food",
                    product_url="https://www.costco.com.tw/p/10002",
                    image_url=None,
                    crawled_at=datetime(2026, 3, 19, 10, 0, 0),
                    currency="TWD",
                ),
                ProductSnapshot(
                    name="A Item",
                    sku="10001",
                    price=10.0,
                    category="Electronics",
                    product_url="https://www.costco.com.tw/p/10001",
                    image_url=None,
                    crawled_at=datetime(2026, 3, 19, 10, 0, 0),
                    currency="TWD",
                ),
            ]
        )
        out = store.export_latest_prices_json(tmp_path / "latest.json", order_by="name")
        content = out.read_text(encoding="utf-8")
        assert "A Item" in content
        assert "B Item" in content
    finally:
        store.close()

