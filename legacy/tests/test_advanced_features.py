from datetime import datetime

from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.storage import SQLiteStore


def test_stock_events_and_subscription_flow(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        snap1 = ProductSnapshot(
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
        save1 = store.save_snapshots([snap1])
        store.finalize_stock_for_category("咖啡", save1.seen_skus, snap1.crawled_at)

        # mark out-of-stock by finalizing with empty seen set
        store.finalize_stock_for_category("咖啡", set(), datetime(2026, 3, 20, 8, 0, 0))
        events = store.get_stock_events(days=30, now=datetime(2026, 3, 21, 8, 0, 0))
        assert any(event["event_type"] == "out_of_stock" for event in events)

        store.add_keyword_subscription("coffee", min_drop_pct=5)
        subs = store.list_keyword_subscriptions(enabled_only=True)
        assert len(subs) == 1
        assert subs[0]["keyword"] == "coffee"
    finally:
        store.close()

