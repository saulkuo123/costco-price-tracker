from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True)
class ProductSnapshot:
    name: str
    sku: str | None
    price: float | None
    category: str | None
    product_url: str
    image_url: str | None
    crawled_at: datetime
    brand: str | None = None
    is_available: bool = True
    currency: str | None = None
    promo_start: str | None = None
    promo_end: str | None = None
    promo_discount: float | None = None
