from datetime import date, datetime

from costco_tracker_legacy.models import ProductSnapshot
from costco_tracker_legacy.service import TrackerService
from costco_tracker_legacy.storage import SQLiteStore


def test_preview_alerts_filters_stock_events_by_run_date(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        snap = ProductSnapshot(
            name="Coffee Bean",
            sku="70001",
            price=100.0,
            category="咖啡",
            product_url="https://www.costco.com.tw/p/70001",
            image_url=None,
            crawled_at=datetime(2026, 3, 18, 8, 0, 0),
            brand="BrandA",
            is_available=True,
            currency="TWD",
        )
        save = store.save_snapshots([snap])
        store.finalize_stock_for_category("咖啡", save.seen_skus, snap.crawled_at)
        store.finalize_stock_for_category("咖啡", set(), datetime(2026, 3, 19, 8, 0, 0))

        service = TrackerService(store=store, crawler=None, notifier=None)  # type: ignore[arg-type]
        day1 = service.preview_alerts(run_date=date(2026, 3, 18))
        day2 = service.preview_alerts(run_date=date(2026, 3, 19))

        assert day1["stock_events"] == 0
        assert day2["stock_events"] >= 1
    finally:
        store.close()


class _DummySettings:
    alert_cooldown_minutes = 999
    summary_cooldown_minutes = 999


class _DummyNotifier:
    def __init__(self) -> None:
        self.settings = _DummySettings()
        self.calls = 0

    def available_channels(self) -> list[str]:
        return ["discord"]

    def notify(self, message: str, channels=None):  # noqa: ANN001
        self.calls += 1
        return ["discord"]


class _DummyCrawler:
    def __init__(self) -> None:
        self.max_pages = None
        self.delay_seconds = None

    def fetch_category(self, category_url: str, max_pages: int, delay_seconds: float, sort_key: str):  # noqa: ANN001
        self.max_pages = max_pages
        self.delay_seconds = delay_seconds
        return []


def test_compare_notify_respects_alert_cooldown(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        day1 = datetime(2026, 3, 18, 9, 0, 0)
        day2 = datetime(2026, 3, 19, 9, 0, 0)
        store.save_snapshots(
            [
                ProductSnapshot(
                    name="Coffee Bean",
                    sku="71001",
                    price=100.0,
                    category="咖啡",
                    product_url="https://www.costco.com.tw/p/71001",
                    image_url=None,
                    crawled_at=day1,
                    brand="BrandA",
                    is_available=True,
                    currency="TWD",
                ),
                ProductSnapshot(
                    name="Coffee Bean",
                    sku="71001",
                    price=80.0,
                    category="咖啡",
                    product_url="https://www.costco.com.tw/p/71001",
                    image_url=None,
                    crawled_at=day2,
                    brand="BrandA",
                    is_available=True,
                    currency="TWD",
                ),
            ]
        )
        notifier = _DummyNotifier()
        service = TrackerService(store=store, crawler=None, notifier=notifier)  # type: ignore[arg-type]
        first = service.compare_and_notify(run_date=date(2026, 3, 19))
        second = service.compare_and_notify(run_date=date(2026, 3, 19))
        assert first[2] == ["discord"]
        assert second[2] == []
        assert notifier.calls == 1
    finally:
        store.close()


def test_crawl_category_clamps_max_pages_and_delay(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        crawler = _DummyCrawler()
        service = TrackerService(store=store, crawler=crawler, notifier=None)
        service.crawl_category(
            category_url="https://www.costco.com.tw/search?q=%3Arelevance",
            max_pages=9999,
            delay_seconds=99.0,
        )
        assert crawler.max_pages == 20
        assert crawler.delay_seconds == 10.0
    finally:
        store.close()
