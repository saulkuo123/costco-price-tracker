from datetime import date, datetime

from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.storage import SQLiteStore


def test_compare_yesterday_today_and_new_products(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        day1 = datetime(2026, 3, 18, 9, 0, 0)
        day2 = datetime(2026, 3, 19, 9, 0, 0)

        store.save_snapshots(
            [
                ProductSnapshot(
                    name="Protein Bar",
                    sku="10001",
                    price=12.0,
                    category="Snacks",
                    product_url="https://www.costco.com/protein-bar-10001.html",
                    image_url=None,
                    crawled_at=day1,
                    currency="USD",
                )
            ]
        )
        store.save_snapshots(
            [
                ProductSnapshot(
                    name="Protein Bar",
                    sku="10001",
                    price=14.0,
                    category="Snacks",
                    product_url="https://www.costco.com/protein-bar-10001.html",
                    image_url=None,
                    crawled_at=day2,
                    currency="USD",
                ),
                ProductSnapshot(
                    name="New Almond Milk",
                    sku="20002",
                    price=8.5,
                    category="Drinks",
                    product_url="https://www.costco.com/almond-milk-20002.html",
                    image_url=None,
                    crawled_at=day2,
                    currency="USD",
                ),
            ]
        )

        changes, new_products = store.compare_yesterday_today(run_date=date(2026, 3, 19))
        assert len(changes) == 1
        assert changes[0]["sku"] == "10001"
        assert changes[0]["old_price"] == 12.0
        assert changes[0]["new_price"] == 14.0
        assert len(new_products) == 1
        assert new_products[0]["sku"] == "20002"
        assert store.count_latest_products() == 2
        assert any(row["sku"] == "20002" for row in store.get_recent_samples(limit=5))
    finally:
        store.close()
