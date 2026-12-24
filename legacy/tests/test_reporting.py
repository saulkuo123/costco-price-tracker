from datetime import date

from costco_tracker_legacy.reporting import build_daily_report


def test_build_daily_report_has_summary(tmp_path) -> None:
    class FakeRow(dict):
        def __getitem__(self, item):
            return dict.__getitem__(self, item)

    changes = [
        FakeRow(
            sku="10001",
            name="Protein Bar",
            product_url="https://www.costco.com.tw/p/10001",
            old_price=12.0,
            new_price=10.0,
            currency="TWD",
            old_time="2026-03-18T09:00:00",
            new_time="2026-03-19T09:00:00",
        )
    ]
    new_products = [
        FakeRow(
            sku="20002",
            name="New Juice",
            product_url="https://www.costco.com.tw/p/20002",
            first_seen_at="2026-03-19T09:00:00",
        )
    ]

    report = build_daily_report(date(2026, 3, 19), changes, new_products)
    assert report["summary"]["price_changes"] == 1
    assert report["summary"]["new_products"] == 1
    assert report["price_changes"][0]["delta"] == -2.0

