from datetime import datetime

from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.storage import SQLiteStore


def test_category_insights_and_watchlist(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        store.save_snapshots(
            [
                ProductSnapshot(
                    name="BrandA 咖啡豆 1kg",
                    sku="50001",
                    price=300.0,
                    category="咖啡",
                    product_url="https://www.costco.com.tw/p/50001",
                    image_url=None,
                    crawled_at=datetime(2026, 3, 19, 8, 0, 0),
                    brand="BrandA",
                    currency="TWD",
                ),
                ProductSnapshot(
                    name="BrandB 耳機 X1",
                    sku="50002",
                    price=1200.0,
                    category="耳機、麥克風",
                    product_url="https://www.costco.com.tw/p/50002",
                    image_url=None,
                    crawled_at=datetime(2026, 3, 19, 8, 0, 0),
                    brand="BrandB",
                    currency="TWD",
                ),
            ]
        )

        insights = store.get_category_insights(segment="all", limit=10)
        assert len(insights) >= 2

        watch = store.suggest_watch_keywords(segment="all", limit=5)
        assert len(watch) > 0
    finally:
        store.close()

