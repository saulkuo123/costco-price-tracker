from datetime import datetime

from costco_tracker_legacy.crawler import CostcoCrawler


def test_apply_sort_to_query() -> None:
    assert CostcoCrawler._apply_sort_to_query(":relevance:category:90104", "price-asc") == ":price-asc:category:90104"
    assert CostcoCrawler._apply_sort_to_query(":relevance", "newest") == ":newest"
    assert CostcoCrawler._apply_sort_to_query("keyword", "price-desc") == "keyword"


def test_extract_tw_category_code() -> None:
    assert CostcoCrawler._extract_tw_category_code("https://www.costco.com.tw/c/hot-buys") == "hot-buys"
    assert CostcoCrawler._extract_tw_category_code("https://www.costco.com.tw/search?category=90104") == "90104"


def test_extract_tw_product_keep_zero_price() -> None:
    row = CostcoCrawler._extract_tw_product(
        product={
            "name": "Sample Product",
            "code": "12345",
            "url": "/p/12345",
            "discountPrice": {"value": 0, "currencyIso": "TWD", "formattedValue": "$99.00"},
            "categories": [{"name": "測試分類"}],
        },
        category_url="https://www.costco.com.tw/search?q=:relevance",
        crawled_at=datetime(2026, 3, 19, 8, 0, 0),
        category_fallback=None,
    )
    assert row is not None
    assert row.price == 0.0


def test_infer_availability_from_nested_stock_status() -> None:
    assert CostcoCrawler._infer_availability({"stock": {"stockLevelStatus": "inStock"}}) is True
    assert CostcoCrawler._infer_availability({"stock": {"stockLevelStatus": "outOfStock"}}) is False


def test_extract_tw_product_prefers_price_over_discount_price_and_extracts_promo() -> None:
    row = CostcoCrawler._extract_tw_product(
        product={
            "name": "Promo Product",
            "code": "12346",
            "url": "/p/12346",
            "discountPrice": {"value": 74, "currencyIso": "TWD"},
            "price": {"value": 305, "currencyIso": "TWD"},
            "discountStartDate": "2026-03-15T16:00:00.000Z",
            "discountEndDate": "2026-04-12T15:59:59.999Z",
            "couponDiscount": {"discountValue": 74},
            "categories": [{"name": "餅乾、洋芋片"}],
        },
        category_url="https://www.costco.com.tw/search?q=:relevance",
        crawled_at=datetime(2026, 3, 19, 8, 0, 0),
        category_fallback=None,
    )
    assert row is not None
    assert row.price == 305.0
    assert row.promo_discount == 74.0
    assert row.promo_end == "2026-04-12T15:59:59.999Z"


def test_fetch_category_blocks_non_costco_host() -> None:
    crawler = CostcoCrawler()
    try:
        try:
            crawler.fetch_category("https://example.com/products", max_pages=1)
            assert False, "expected ValueError for non-Costco host"
        except ValueError as exc:
            assert "blocked non-Costco host" in str(exc)
    finally:
        crawler.session.close()


def test_extract_tw_product_rejects_javascript_url() -> None:
    row = CostcoCrawler._extract_tw_product(
        product={
            "name": "Unsafe URL Product",
            "code": "99999",
            "url": "javascript:alert(1)",
            "price": {"value": 100, "currencyIso": "TWD"},
        },
        category_url="https://www.costco.com.tw/search?q=:relevance",
        crawled_at=datetime(2026, 3, 19, 8, 0, 0),
        category_fallback="測試分類",
    )
    assert row is not None
    assert row.product_url == "https://www.costco.com.tw/search?q=:relevance"


def test_extract_tw_product_rejects_non_costco_absolute_url() -> None:
    row = CostcoCrawler._extract_tw_product(
        product={
            "name": "External URL Product",
            "code": "99998",
            "url": "https://evil.example.com/p/99998",
            "price": {"value": 100, "currencyIso": "TWD"},
        },
        category_url="https://www.costco.com.tw/search?q=:relevance",
        crawled_at=datetime(2026, 3, 19, 8, 0, 0),
        category_fallback="測試分類",
    )
    assert row is not None
    assert row.product_url == "https://www.costco.com.tw/search?q=:relevance"
