from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from sqlite3 import Row
from typing import Any


def build_daily_report(
    run_date: date,
    changes: list[Row],
    new_products: list[Row],
    top_n: int = 50,
) -> dict[str, Any]:
    change_rows = []
    for row in changes[:top_n]:
        old_price = row["old_price"]
        new_price = row["new_price"]
        delta = None if old_price is None or new_price is None else float(new_price) - float(old_price)
        change_rows.append(
            {
                "sku": row["sku"],
                "name": row["name"],
                "url": row["product_url"],
                "currency": row["currency"],
                "old_price": old_price,
                "new_price": new_price,
                "delta": delta,
                "old_time": row["old_time"],
                "new_time": row["new_time"],
            }
        )

    new_rows = []
    for row in new_products[:top_n]:
        new_rows.append(
            {
                "sku": row["sku"],
                "name": row["name"],
                "url": row["product_url"],
                "first_seen_at": row["first_seen_at"],
            }
        )

    return {
        "run_date": run_date.isoformat(),
        "summary": {
            "price_changes": len(changes),
            "new_products": len(new_products),
            "included_changes": len(change_rows),
            "included_new_products": len(new_rows),
        },
        "price_changes": change_rows,
        "new_products": new_rows,
    }


def write_report_json(report: dict[str, Any], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def write_report_markdown(report: dict[str, Any], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    lines.append(f"# Costco Price Tracker Daily Report ({report['run_date']})")
    lines.append("")
    summary = report["summary"]
    lines.append(f"- Price changes: {summary['price_changes']}")
    lines.append(f"- New products: {summary['new_products']}")
    lines.append("")

    lines.append("## Price Changes")
    if not report["price_changes"]:
        lines.append("")
        lines.append("No price changes.")
    else:
        lines.append("")
        lines.append("| SKU | Name | Old | New | Delta | URL |")
        lines.append("| --- | --- | ---: | ---: | ---: | --- |")
        for row in report["price_changes"]:
            delta = row["delta"]
            delta_text = "N/A" if delta is None else f"{delta:.2f}"
            old_text = "N/A" if row["old_price"] is None else f"{row['old_price']:.2f}"
            new_text = "N/A" if row["new_price"] is None else f"{row['new_price']:.2f}"
            lines.append(
                f"| {row['sku']} | {row['name']} | {old_text} | {new_text} | {delta_text} | {row['url']} |"
            )

    lines.append("")
    lines.append("## New Products")
    if not report["new_products"]:
        lines.append("")
        lines.append("No new products.")
    else:
        lines.append("")
        lines.append("| SKU | Name | First Seen | URL |")
        lines.append("| --- | --- | --- | --- |")
        for row in report["new_products"]:
            lines.append(f"| {row['sku']} | {row['name']} | {row['first_seen_at']} | {row['url']} |")

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target

