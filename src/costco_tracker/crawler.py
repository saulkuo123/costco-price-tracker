from __future__ import annotations

import json
import re
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .models import ProductSnapshot

SKU_PATTERN = re.compile(r"(?:item|sku)\s*#?\s*:?\s*(\d{4,})", re.IGNORECASE)
PRICE_PATTERN = re.compile(r"([$€£])?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

CURRENCY_BY_SYMBOL = {"$": "USD", "€": "EUR", "£": "GBP"}
SUPPORTED_SORT_KEYS = {"relevance", "price-asc", "price-desc", "name-asc", "name-desc", "newest"}
IN_STOCK_STATUS = {"instock", "in_stock", "in stock"}
OUT_OF_STOCK_STATUS = {"outofstock", "out_of_stock", "out of stock"}
ALLOWED_FETCH_DOMAINS = {"costco.com.tw", "costco.com"}


def _to_abs_url(base_url: str, raw_url: str | None, require_costco_host: bool = False) -> str | None:
    if not raw_url:
        return None
    candidate = urljoin(base_url, raw_url.strip())
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if require_costco_host and not _is_allowed_host((parsed.hostname or "").lower()):
        return None
    return candidate


def _extract_brand_from_name(name: str) -> str | None:
    token = (name or "").strip().split(" ", 1)[0]
    token = token.strip("[]()")
    return token[:40] if token else None


def parse_price(text: str | None) -> tuple[float | None, str | None]:
    if not text:
        return None, None
    match = PRICE_PATTERN.search(text)
    if not match:
        return None, None
    symbol = match.group(1)
    amount = match.group(2).replace(",", "")
    try:
        price = float(Decimal(amount))
    except (InvalidOperation, ValueError):
        return None, None
    return price, CURRENCY_BY_SYMBOL.get(symbol)


class CostcoCrawler:
    def __init__(self, timeout: int = 20):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            }
        )

    def fetch_category(
        self,
        category_url: str,
        max_pages: int = 1,
        delay_seconds: float = 1.0,
        sort_key: str = "relevance",
    ) -> list[ProductSnapshot]:
        self._validate_fetch_url(category_url)
        parsed = urlparse(category_url)
        now = datetime.now()
        normalized_sort_key = self._normalize_sort_key(sort_key)

        if parsed.netloc.lower().endswith("costco.com.tw"):
            api_snapshots = self._fetch_tw_category_api(
                category_url=category_url,
                crawled_at=now,
                max_pages=max_pages,
                delay_seconds=delay_seconds,
                sort_key=normalized_sort_key,
                raw_payloads=None,
            )
            if api_snapshots:
                return api_snapshots

        snapshots: list[ProductSnapshot] = []
        next_url: str | None = category_url
        seen_keys: set[tuple[str | None, str]] = set()

        for _ in range(max_pages):
            if not next_url:
                break
            html = self._get(next_url)
            page_items = self.parse_listing(html, next_url, now)

            for item in page_items:
                key = (item.sku, item.product_url)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                snapshots.append(item)

            next_url = self._extract_next_page_url(html, next_url)
            if next_url:
                time.sleep(delay_seconds)

        return snapshots

    def fetch_category_with_raw(
        self,
        category_url: str,
        max_pages: int = 1,
        delay_seconds: float = 1.0,
        sort_key: str = "relevance",
    ) -> tuple[list[ProductSnapshot], list[dict[str, Any]]]:
        self._validate_fetch_url(category_url)
        parsed = urlparse(category_url)
        if not parsed.netloc.lower().endswith("costco.com.tw"):
            rows = self.fetch_category(
                category_url=category_url,
                max_pages=max_pages,
                delay_seconds=delay_seconds,
                sort_key=sort_key,
            )
            return rows, []

        raw_payloads: list[dict[str, Any]] = []
        rows = self._fetch_tw_category_api(
            category_url=category_url,
            crawled_at=datetime.now(),
            max_pages=max_pages,
            delay_seconds=delay_seconds,
            sort_key=self._normalize_sort_key(sort_key),
            raw_payloads=raw_payloads,
        )
        return rows, raw_payloads

    def _fetch_tw_category_api(
        self,
        category_url: str,
        crawled_at: datetime,
        max_pages: int,
        delay_seconds: float,
        sort_key: str,
        raw_payloads: list[dict[str, Any]] | None,
    ) -> list[ProductSnapshot]:
        parsed = urlparse(category_url)
        domain = f"{parsed.scheme}://{parsed.netloc}"
        endpoint = f"{domain}/rest/v2/taiwan/products/search"

        category_code = self._extract_tw_category_code(category_url)
        raw_q = parse_qs(parsed.query).get("q", [None])[0]
        query_expression = unquote(raw_q) if raw_q else None
        keyword = self._extract_keyword_from_url(category_url)

        strategies: list[dict[str, str]] = []
        if category_code:
            strategies.append({"query": "", "category": category_code})
        if query_expression:
            strategies.append({"query": query_expression})
        if keyword:
            strategies.append({"query": f":relevance:query:{keyword}"})
        strategies.append({"query": ":relevance"})

        deduped: list[dict[str, str]] = []
        seen: set[tuple[tuple[str, str], ...]] = set()
        for strategy in strategies:
            key = tuple(sorted(strategy.items()))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(strategy)

        for strategy in deduped:
            rows = self._run_tw_search(
                endpoint=endpoint,
                strategy=strategy,
                category_url=category_url,
                crawled_at=crawled_at,
                max_pages=max_pages,
                delay_seconds=delay_seconds,
                sort_key=sort_key,
                raw_payloads=raw_payloads,
            )
            if rows:
                return rows
        return []

    def _run_tw_search(
        self,
        endpoint: str,
        strategy: dict[str, str],
        category_url: str,
        crawled_at: datetime,
        max_pages: int,
        delay_seconds: float,
        sort_key: str,
        raw_payloads: list[dict[str, Any]] | None,
    ) -> list[ProductSnapshot]:
        rows: list[ProductSnapshot] = []
        seen_keys: set[tuple[str | None, str]] = set()
        category_fallback = strategy.get("category")
        current_page = 0

        query_value = strategy.get("query")
        adjusted_query = self._apply_sort_to_query(query_value, sort_key) if query_value is not None else None

        while current_page < max_pages:
            params: dict[str, Any] = {
                "fields": "FULL",
                "pageSize": 24,
                "currentPage": current_page,
                "lang": "zh_TW",
                "curr": "TWD",
            }
            params.update(strategy)
            if adjusted_query is not None:
                params["query"] = adjusted_query

            response = self._get_json_with_retry(endpoint, params)
            if response.status_code >= 400:
                return []
            payload = response.json()

            if raw_payloads is not None:
                raw_payloads.append(
                    {
                        "fetched_at": datetime.now().isoformat(timespec="seconds"),
                        "endpoint": endpoint,
                        "params": dict(params),
                        "payload": payload,
                    }
                )

            products = payload.get("products") or []
            if not products and current_page == 0:
                return []
            if not products:
                break
            for product in products:
                if not isinstance(product, dict):
                    continue
                row = self._extract_tw_product(
                    product=product,
                    category_url=category_url,
                    crawled_at=crawled_at,
                    category_fallback=category_fallback,
                )
                if row:
                    key = (row.sku, row.product_url)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    rows.append(row)

            pagination = payload.get("pagination") or {}
            total_pages = int(pagination.get("totalPages") or 0)
            current_page += 1
            if total_pages and current_page >= total_pages:
                break
            if current_page < max_pages:
                time.sleep(delay_seconds)
        return rows

    def discover_tw_categories(self, limit: int = 100) -> list[dict[str, Any]]:
        endpoint = "https://www.costco.com.tw/rest/v2/taiwan/products/search"
        response = self._get_json_with_retry(
            endpoint,
            {
                "query": ":relevance",
                "currentPage": 0,
                "pageSize": 1,
                "fields": "FULL",
                "lang": "zh_TW",
                "curr": "TWD",
            },
        )
        response.raise_for_status()
        payload = response.json()
        facets = payload.get("facets") or []
        category_facet = next((facet for facet in facets if facet.get("name") == "category"), None)
        values = category_facet.get("values", []) if isinstance(category_facet, dict) else []
        rows: list[dict[str, Any]] = []
        for value in values[:limit]:
            if not isinstance(value, dict):
                continue
            query_data = value.get("query") or {}
            nested_query = query_data.get("query") or {}
            rows.append(
                {
                    "code": value.get("code"),
                    "name": value.get("name"),
                    "count": value.get("count"),
                    "query": nested_query.get("value"),
                    "url": query_data.get("url"),
                }
            )
        rows.sort(key=lambda item: int(item.get("count") or 0), reverse=True)
        return rows[:limit]

    def recommend_tw_focus_categories(self, limit: int = 30) -> list[dict[str, Any]]:
        categories = self.discover_tw_categories(limit=200)
        food_keywords = ("食品", "飲", "零食", "咖啡", "茶", "餅乾", "冷凍", "冷藏", "沖泡", "米", "麵")
        electronics_keywords = ("電子", "電腦", "手機", "平板", "電視", "耳機", "家電", "鍵盤", "滑鼠", "充電", "電")

        rows: list[dict[str, Any]] = []
        for row in categories:
            name = str(row.get("name") or "")
            tags: list[str] = []
            if any(keyword in name for keyword in food_keywords):
                tags.append("food")
            if any(keyword in name for keyword in electronics_keywords):
                tags.append("electronics")
            if tags:
                enriched = dict(row)
                enriched["tags"] = tags
                rows.append(enriched)
        rows.sort(key=lambda item: int(item.get("count") or 0), reverse=True)
        return rows[:limit]

    def _get_json_with_retry(self, url: str, params: dict[str, Any], attempts: int = 3) -> requests.Response:
        self._validate_fetch_url(url)
        last_exc: Exception | None = None
        for idx in range(attempts):
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                self._validate_fetch_url(resp.url)
                if resp.status_code >= 500 and idx + 1 < attempts:
                    time.sleep(0.8 * (idx + 1))
                    continue
                return resp
            except requests.RequestException as exc:
                last_exc = exc
                if idx + 1 < attempts:
                    time.sleep(0.8 * (idx + 1))
                    continue
                raise
        if last_exc:
            raise last_exc
        raise RuntimeError("unreachable retry state")

    @staticmethod
    def _normalize_sort_key(sort_key: str) -> str:
        value = (sort_key or "relevance").strip().lower()
        return value if value in SUPPORTED_SORT_KEYS else "relevance"

    @staticmethod
    def _apply_sort_to_query(raw_query: str | None, sort_key: str) -> str | None:
        if raw_query is None:
            return None
        q = raw_query.strip()
        if not q:
            return q
        if not q.startswith(":"):
            return q

        segments = q.split(":")
        if len(segments) > 1:
            segments[1] = sort_key
        return ":".join(segments)

    @staticmethod
    def _extract_tw_product(
        product: dict[str, Any],
        category_url: str,
        crawled_at: datetime,
        category_fallback: str | None,
    ) -> ProductSnapshot | None:
        name = str(product.get("name", "")).strip()
        if not name:
            return None

        sku_raw = product.get("code")
        sku = str(sku_raw).strip() if sku_raw else None

        # Costco TW payload frequently uses discountPrice as "discount amount", not final sell price.
        price_obj = product.get("price") or product.get("basePrice") or product.get("discountPrice") or {}
        raw_price = price_obj.get("value")
        try:
            price = float(raw_price) if raw_price is not None else None
        except (TypeError, ValueError):
            price = None
        currency = price_obj.get("currencyIso")
        if price is None and price_obj.get("formattedValue"):
            parsed_price, parsed_currency = parse_price(str(price_obj.get("formattedValue")))
            price = parsed_price
            currency = currency or parsed_currency
        currency = str(currency) if currency else "TWD"

        product_url = (
            _to_abs_url("https://www.costco.com.tw", product.get("url"), require_costco_host=True) or category_url
        )

        image_url = None
        images = product.get("images")
        if isinstance(images, list):
            for image in images:
                if not isinstance(image, dict):
                    continue
                image_url = _to_abs_url("https://www.costco.com.tw", image.get("url"))
                if image_url:
                    break

        category = category_fallback
        categories = product.get("categories")
        if isinstance(categories, list) and categories:
            first = categories[0]
            if isinstance(first, dict):
                category = first.get("name") or first.get("code") or category_fallback

        brand = product.get("brand")
        if isinstance(brand, dict):
            brand = brand.get("name") or brand.get("code")
        elif not isinstance(brand, str):
            brand = None

        available = CostcoCrawler._infer_availability(product)
        promo_start, promo_end, promo_discount = CostcoCrawler._extract_promo_fields(product)

        return ProductSnapshot(
            name=name,
            sku=sku,
            price=price,
            category=category,
            product_url=product_url,
            image_url=image_url,
            crawled_at=crawled_at,
            brand=(str(brand).strip() if brand else _extract_brand_from_name(name)),
            is_available=available,
            currency=currency,
            promo_start=promo_start,
            promo_end=promo_end,
            promo_discount=promo_discount,
        )

    @staticmethod
    def _infer_availability(product: dict[str, Any]) -> bool:
        # Costco TW payload often puts stock status under nested "stock.stockLevelStatus".
        top = product.get("stockLevelStatus")
        nested_stock = product.get("stock") if isinstance(product.get("stock"), dict) else {}
        nested = nested_stock.get("stockLevelStatus")
        for raw in (top, nested):
            if not raw:
                continue
            norm = str(raw).strip().lower()
            if norm in OUT_OF_STOCK_STATUS:
                return False
            if norm in IN_STOCK_STATUS:
                return True

        if isinstance(product.get("availableForPickup"), bool) and product.get("availableForPickup") is False:
            return False
        if isinstance(product.get("buyNowEnabled"), bool) and product.get("buyNowEnabled") is False:
            return False
        return True

    @staticmethod
    def _extract_promo_fields(product: dict[str, Any]) -> tuple[str | None, str | None, float | None]:
        start = product.get("discountStartDate")
        end = product.get("discountEndDate")
        coupon = product.get("couponDiscount")
        discount: float | None = None
        if isinstance(coupon, dict):
            value = coupon.get("discountValue")
            try:
                discount = float(value) if value is not None else None
            except (TypeError, ValueError):
                discount = None
            start = start or coupon.get("discountStartDate")
            end = end or coupon.get("discountEndDate")
        return (
            str(start).strip() if start else None,
            str(end).strip() if end else None,
            discount,
        )

    @staticmethod
    def _extract_tw_category_code(url: str) -> str | None:
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        if params.get("category"):
            return params["category"][0].strip() or None

        parts = [part for part in parsed.path.split("/") if part]
        if "c" in parts:
            idx = parts.index("c")
            if idx + 1 < len(parts):
                return parts[idx + 1].strip() or None
        return None

    @staticmethod
    def _extract_keyword_from_url(url: str) -> str | None:
        parsed = urlparse(url)
        parts = [part for part in parsed.path.split("/") if part]
        keyword: str | None = None
        if "c" in parts:
            idx = parts.index("c")
            if idx >= 1:
                keyword = parts[idx - 1]
            elif idx + 1 < len(parts):
                keyword = parts[idx + 1]
        elif parts:
            keyword = parts[-1]

        if not keyword:
            return None
        keyword = keyword.strip().replace("-", " ").replace("_", " ")
        if keyword.lower() in {"c", "search"}:
            return None
        return keyword

    def _get(self, url: str) -> str:
        self._validate_fetch_url(url)
        resp = self.session.get(url, timeout=self.timeout)
        self._validate_fetch_url(resp.url)
        resp.raise_for_status()
        return resp.text

    @staticmethod
    def _validate_fetch_url(url: str) -> None:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if scheme not in {"http", "https"}:
            raise ValueError(f"unsupported URL scheme: {scheme or '(empty)'}")
        if not _is_allowed_host(host):
            raise ValueError(f"blocked non-Costco host: {host or '(empty)'}")

    @staticmethod
    def parse_listing(html: str, page_url: str, crawled_at: datetime) -> list[ProductSnapshot]:
        soup = BeautifulSoup(html, "html.parser")
        category = CostcoCrawler._extract_category(soup)
        rows: list[ProductSnapshot] = []

        rows.extend(CostcoCrawler._extract_from_json_ld(soup, page_url, category, crawled_at))
        if rows:
            return rows

        cards = soup.select(
            "[data-product-id], [data-item-id], .product, .product-tile, li.product-item, article.product-item"
        )
        for card in cards:
            snapshot = CostcoCrawler._extract_from_card(
                card, page_url=page_url, category=category, crawled_at=crawled_at
            )
            if snapshot:
                rows.append(snapshot)
        return rows

    @staticmethod
    def _extract_from_json_ld(
        soup: BeautifulSoup, page_url: str, category: str | None, crawled_at: datetime
    ) -> list[ProductSnapshot]:
        rows: list[ProductSnapshot] = []
        scripts = soup.select("script[type='application/ld+json']")
        for script in scripts:
            raw = script.get_text(strip=True)
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            candidates = payload if isinstance(payload, list) else [payload]
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                product = CostcoCrawler._as_product_from_json(item)
                if not product:
                    continue
                name = str(product.get("name", "")).strip()
                if not name:
                    continue
                product_url = _to_abs_url(page_url, product.get("url"), require_costco_host=True) or page_url
                image_url = _to_abs_url(page_url, CostcoCrawler._first_image_url(product.get("image")))
                sku = str(product.get("sku")).strip() if product.get("sku") else None
                price, currency = CostcoCrawler._price_from_offer(product.get("offers"))
                rows.append(
                    ProductSnapshot(
                        name=name,
                        sku=sku,
                        price=price,
                        category=category,
                        product_url=product_url,
                        image_url=image_url,
                        crawled_at=crawled_at,
                        brand=_extract_brand_from_name(name),
                        currency=currency,
                    )
                )
        return rows

    @staticmethod
    def _as_product_from_json(item: dict[str, Any]) -> dict[str, Any] | None:
        item_type = str(item.get("@type", "")).lower()
        if item_type == "product":
            return item
        graph = item.get("@graph")
        if isinstance(graph, list):
            for node in graph:
                if not isinstance(node, dict):
                    continue
                if str(node.get("@type", "")).lower() == "product":
                    return node
        if item.get("itemListElement") and isinstance(item["itemListElement"], list):
            for node in item["itemListElement"]:
                if not isinstance(node, dict):
                    continue
                target = node.get("item")
                if isinstance(target, dict) and str(target.get("@type", "")).lower() == "product":
                    return target
        return None

    @staticmethod
    def _price_from_offer(offers: Any) -> tuple[float | None, str | None]:
        if isinstance(offers, list) and offers:
            offers = offers[0]
        if not isinstance(offers, dict):
            return None, None
        raw_price = offers.get("price")
        currency = offers.get("priceCurrency")
        if raw_price is None:
            return None, str(currency) if currency else None
        try:
            price = float(Decimal(str(raw_price)))
        except (InvalidOperation, ValueError):
            return None, str(currency) if currency else None
        return price, str(currency) if currency else None

    @staticmethod
    def _first_image_url(image: Any) -> str | None:
        if isinstance(image, str):
            return image
        if isinstance(image, list) and image:
            first = image[0]
            return str(first) if first else None
        return None

    @staticmethod
    def _extract_from_card(
        card: Any, page_url: str, category: str | None, crawled_at: datetime
    ) -> ProductSnapshot | None:
        name_el = card.select_one(
            "[data-testid='product-name'], .description a, .product-name, h3 a, h2 a, a"
        )
        name = name_el.get_text(" ", strip=True) if name_el else ""
        if not name:
            return None

        link = name_el.get("href") if name_el else None
        product_url = _to_abs_url(page_url, link, require_costco_host=True) or page_url

        image_el = card.select_one("img")
        image_url = _to_abs_url(page_url, image_el.get("src") if image_el else None)

        sku = (
            card.get("data-product-id")
            or card.get("data-item-id")
            or CostcoCrawler._extract_sku(card.get_text(" ", strip=True))
        )
        sku = str(sku).strip() if sku else None

        price_el = card.select_one(
            "[data-testid='price'], .price, .value, .product-price, .your-price"
        )
        price_text = price_el.get_text(" ", strip=True) if price_el else card.get_text(" ", strip=True)
        price, currency = parse_price(price_text)

        return ProductSnapshot(
            name=name,
            sku=sku,
            price=price,
            category=category,
            product_url=product_url,
            image_url=image_url,
            crawled_at=crawled_at,
            brand=_extract_brand_from_name(name),
            currency=currency,
        )

    @staticmethod
    def _extract_sku(text: str) -> str | None:
        match = SKU_PATTERN.search(text)
        return match.group(1) if match else None

    @staticmethod
    def _extract_category(soup: BeautifulSoup) -> str | None:
        breadcrumb = soup.select(
            ".breadcrumb li, nav[aria-label='Breadcrumb'] li, [data-testid='breadcrumb'] li"
        )
        names = [node.get_text(" ", strip=True) for node in breadcrumb if node.get_text(strip=True)]
        if names:
            return names[-1]
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if title:
            return title.split("|")[0].strip()
        return None

    @staticmethod
    def _extract_next_page_url(html: str, page_url: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        next_link = soup.select_one("a[rel='next'], a[aria-label='Next'], .next a")
        if not next_link:
            return None
        href = next_link.get("href")
        return _to_abs_url(page_url, href)

    @staticmethod
    def normalize_domain(url: str) -> str:
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}"


def _is_allowed_host(host: str) -> bool:
    if not host:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in ALLOWED_FETCH_DOMAINS)
