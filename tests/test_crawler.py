from datetime import datetime
from pathlib import Path

from costco_tracker.crawler import CostcoCrawler


def test_parse_listing_from_sample_html() -> None:
    html = Path("examples/sample_listing.html").read_text(encoding="utf-8")
    rows = CostcoCrawler.parse_listing(
        html=html,
        page_url="https://www.costco.com/snacks.html",
        crawled_at=datetime(2026, 3, 19, 9, 0, 0),
    )

    assert len(rows) == 2
    assert rows[0].name == "Kirkland Mixed Nuts"
    assert rows[0].sku == "1777766"
    assert rows[0].price == 15.99
    assert rows[0].category == "Snacks"
    assert rows[0].product_url == "https://www.costco.com/abc-snack-1777766.html"

