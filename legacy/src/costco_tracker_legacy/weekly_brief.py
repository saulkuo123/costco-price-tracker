from __future__ import annotations

from datetime import date
from pathlib import Path

from .storage import SQLiteStore


def generate_weekly_brief(store: SQLiteStore, output_path: str | Path, days: int = 7) -> Path:
    drops = store.get_price_drop_rank(limit=15)
    stock = store.get_stock_events(days=days, limit=20)
    brands = store.get_brand_dashboard(limit=10)
    food_index = store.get_daily_price_index(segment="food", days=days)
    elec_index = store.get_daily_price_index(segment="electronics", days=days)
    quality = store.get_quality_report()
    new_items = store.get_new_product_tracking(days=days, limit=20)

    lines: list[str] = []
    lines.append(f"# Costco TW Weekly Brief ({date.today().isoformat()})")
    lines.append("")
    lines.append("## Snapshot")
    lines.append(f"- Quality status: {quality['status']}")
    lines.append(f"- Total products: {quality['total_products']}")
    lines.append(f"- Unavailable products: {quality['unavailable_products']}")
    lines.append(f"- New products ({days}d): {len(new_items)}")
    lines.append("")

    lines.append("## Top Drops")
    if drops:
        for row in drops:
            lines.append(f"- {row['name']} ({row['sku']}): -{row['drop_pct']:.1f}%")
    else:
        lines.append("- No drop events.")
    lines.append("")

    lines.append("## Stock Events")
    if stock:
        for row in stock:
            lines.append(f"- {row['crawled_at']} [{row['event_type']}] {row['name']}")
    else:
        lines.append("- No stock events.")
    lines.append("")

    lines.append("## Food / Electronics Index")
    if food_index:
        latest = food_index[-1]
        lines.append(f"- Food latest avg: {latest['avg_price']:.2f} ({latest['date']})")
    if elec_index:
        latest = elec_index[-1]
        lines.append(f"- Electronics latest avg: {latest['avg_price']:.2f} ({latest['date']})")
    if not food_index and not elec_index:
        lines.append("- No index data.")
    lines.append("")

    lines.append("## Top Brands")
    for row in brands:
        avg = "N/A" if row["avg_price"] is None else f"{row['avg_price']:.2f}"
        lines.append(f"- {row['brand']}: products={row['product_count']}, avg={avg}")
    lines.append("")

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target

