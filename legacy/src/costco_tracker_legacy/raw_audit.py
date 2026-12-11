from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any


def audit_raw_payload_dir(path: str | Path) -> dict[str, Any]:
    root = Path(path)
    files = sorted(root.rglob("*.json"))
    valid_files = 0
    invalid_files = 0
    total_products = 0
    missing_products_key = 0
    categories: set[str] = set()
    hidden_price_products = 0
    missing_price_products = 0
    nested_stock_only_products = 0
    stock_status_counter: Counter[str] = Counter()
    sample_errors: list[str] = []

    for file in files:
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            invalid_files += 1
            if len(sample_errors) < 5:
                sample_errors.append(f"{file}: parse_error={exc}")
            continue

        if not isinstance(payload, dict):
            invalid_files += 1
            if len(sample_errors) < 5:
                sample_errors.append(f"{file}: payload_not_object")
            continue

        valid_files += 1
        body = payload.get("payload")
        if not isinstance(body, dict) or "products" not in body:
            missing_products_key += 1
            continue

        products = body.get("products") or []
        total_products += len(products)
        params = payload.get("params") or {}
        if isinstance(params, dict):
            cat = params.get("category")
            if cat:
                categories.add(str(cat))
            q = params.get("query")
            if isinstance(q, str) and ":category:" in q:
                categories.add(q.split(":category:", 1)[1].strip())
        for product in products:
            if not isinstance(product, dict):
                continue
            price_obj = product.get("discountPrice") or product.get("price") or product.get("basePrice") or {}
            if bool(product.get("hidePriceValue")):
                hidden_price_products += 1
            if (not isinstance(price_obj, dict)) or (price_obj.get("value") is None):
                missing_price_products += 1

            top_stock = product.get("stockLevelStatus")
            stock_obj = product.get("stock") if isinstance(product.get("stock"), dict) else {}
            nested_stock = stock_obj.get("stockLevelStatus")
            if top_stock is None and nested_stock is not None:
                nested_stock_only_products += 1
            status = str(top_stock or nested_stock or "UNKNOWN").strip() or "UNKNOWN"
            stock_status_counter[status] += 1

            for category in product.get("categories") or []:
                if isinstance(category, dict):
                    name = category.get("name")
                    if name:
                        categories.add(str(name))

    return {
        "root": str(root),
        "total_files": len(files),
        "valid_files": valid_files,
        "invalid_files": invalid_files,
        "missing_products_key": missing_products_key,
        "total_products_in_raw": total_products,
        "distinct_categories_in_raw": len(categories),
        "hidden_price_products": hidden_price_products,
        "missing_price_products": missing_price_products,
        "nested_stock_only_products": nested_stock_only_products,
        "stock_status_breakdown": dict(stock_status_counter),
        "sample_errors": sample_errors,
    }
