from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Sequence

from .crawler import CostcoCrawler
from .notifier import Notifier
from .storage import SaveResult, SQLiteStore


@dataclass(slots=True)
class CrawlSummary:
    fetched: int
    inserted_products: int
    updated_products: int
    inserted_prices: int
    raw_payload_files: int = 0
    out_of_stock: int = 0
    restocked: int = 0


class TrackerService:
    def __init__(self, store: SQLiteStore, crawler: CostcoCrawler, notifier: Notifier | None = None):
        self.store = store
        self.crawler = crawler
        self.notifier = notifier

    def crawl_category(
        self,
        category_url: str,
        category_name: str | None = None,
        max_pages: int = 1,
        delay_seconds: float = 1.0,
        sort_key: str = "relevance",
        raw_output_dir: str | Path | None = None,
    ) -> CrawlSummary:
        max_pages = max(1, min(20, int(max_pages)))
        delay_seconds = max(0.0, min(10.0, float(delay_seconds)))
        raw_payload_files = 0
        if raw_output_dir:
            snapshots, payloads = self.crawler.fetch_category_with_raw(
                category_url=category_url,
                max_pages=max_pages,
                delay_seconds=delay_seconds,
                sort_key=sort_key,
            )
            raw_payload_files = self._write_raw_payloads(
                output_dir=raw_output_dir,
                category_url=category_url,
                payloads=payloads,
            )
        else:
            snapshots = self.crawler.fetch_category(
                category_url=category_url,
                max_pages=max_pages,
                delay_seconds=delay_seconds,
                sort_key=sort_key,
            )

        if category_name:
            for snap in snapshots:
                snap.category = category_name

        result: SaveResult = self.store.save_snapshots(snapshots)

        out_of_stock = 0
        restocked = 0
        if snapshots:
            categories = {snap.category for snap in snapshots if snap.category}
            for category in categories:
                out_delta, restock_delta = self.store.finalize_stock_for_category(
                    category=category,
                    seen_skus=result.seen_skus,
                    crawled_at=max(s.crawled_at for s in snapshots),
                )
                out_of_stock += out_delta
                restocked += restock_delta

        out_of_stock += result.out_of_stock
        restocked += result.restocked

        return CrawlSummary(
            fetched=len(snapshots),
            inserted_products=result.inserted_products,
            updated_products=result.updated_products,
            inserted_prices=result.inserted_prices,
            raw_payload_files=raw_payload_files,
            out_of_stock=out_of_stock,
            restocked=restocked,
        )

    def _write_raw_payloads(
        self,
        output_dir: str | Path,
        category_url: str,
        payloads: Sequence[dict],
    ) -> int:
        if not payloads:
            return 0
        path = Path(output_dir)
        path.mkdir(parents=True, exist_ok=True)
        slug = _slugify(category_url)
        count = 0
        for idx, payload in enumerate(payloads, start=1):
            target = path / f"{slug}_p{idx:03d}.json"
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            count += 1
        return count

    def compare_and_notify(
        self,
        run_date: date | None = None,
        min_drop_pct: float = 0.0,
        min_drop_amount: float = 0.0,
        include_new: bool = True,
        include_stock_events: bool = True,
        include_keyword_alerts: bool = True,
    ) -> tuple[int, int, Sequence[str]]:
        changes, new_products = self.store.compare_yesterday_today(run_date=run_date)
        drops = self.store.get_price_drop_rank(
            run_date=run_date,
            limit=50,
            min_drop_pct=min_drop_pct,
            min_drop_amount=min_drop_amount,
        )
        stock_events = []
        if include_stock_events:
            lookback = 2 if run_date else 1
            stock_events = self.store.get_stock_events(days=lookback, limit=200)
            if run_date:
                run_day = run_date.isoformat()
                stock_events = [row for row in stock_events if str(row.get("crawled_at", "")).startswith(run_day)]
            stock_events = stock_events[:50]
        keyword_alerts = self.store.match_keyword_alerts(changes, new_products, limit=100) if include_keyword_alerts else []

        if not drops and (not include_new or not new_products) and not stock_events and not keyword_alerts:
            return 0, 0, []

        lines = ["[Costco TW Tracker] Daily Alert"]

        if drops:
            lines.append("Top price drops:")
            for row in drops[:20]:
                lines.append(
                    f"- {row['name']} ({row['sku']}): {row['old_price']:.2f} -> {row['new_price']:.2f} "
                    f"(-{row['drop_amount']:.2f}, -{row['drop_pct']:.1f}%)\n  {row['product_url']}"
                )

        if include_new and new_products:
            lines.append("New products:")
            for row in new_products[:20]:
                lines.append(f"- {row['name']} ({row['sku']})\n  {row['product_url']}")

        if stock_events:
            lines.append("Stock events:")
            for row in stock_events[:20]:
                lines.append(f"- [{row['event_type']}] {row['name']} ({row['sku']}) at {row['crawled_at']}")

        if keyword_alerts:
            lines.append("Keyword alerts:")
            for row in keyword_alerts[:20]:
                if row["kind"] == "price_drop":
                    lines.append(
                        f"- [{row['keyword']}] drop {row['name']} ({row['sku']}) -{row['drop_pct']:.1f}%\n"
                        f"  {row['product_url']}"
                    )
                else:
                    lines.append(f"- [{row['keyword']}] new {row['name']} ({row['sku']})\n  {row['product_url']}")

        channels: Sequence[str] = []
        if self.notifier:
            channels = self._notify_with_cooldown(
                message="\n".join(lines),
                alert_key=f"daily_alert:{(run_date or date.today()).isoformat()}",
                cooldown_minutes=max(0, self.notifier.settings.alert_cooldown_minutes),
            )
        return len(drops), len(new_products), channels

    def preview_alerts(
        self,
        run_date: date | None = None,
        min_drop_pct: float = 0.0,
        min_drop_amount: float = 0.0,
    ) -> dict:
        changes, new_products = self.store.compare_yesterday_today(run_date=run_date)
        drops = self.store.get_price_drop_rank(
            run_date=run_date,
            limit=50,
            min_drop_pct=min_drop_pct,
            min_drop_amount=min_drop_amount,
        )
        lookback = 2 if run_date else 1
        stock_events = self.store.get_stock_events(days=lookback, limit=200)
        if run_date:
            run_day = run_date.isoformat()
            stock_events = [row for row in stock_events if str(row.get("crawled_at", "")).startswith(run_day)]
        stock_events = stock_events[:50]
        keyword_alerts = self.store.match_keyword_alerts(changes, new_products, limit=100)
        return {
            "run_date": (run_date or date.today()).isoformat(),
            "drop_events": len(drops),
            "new_products": len(new_products),
            "stock_events": len(stock_events),
            "keyword_alerts": len(keyword_alerts),
            "drops": drops,
            "new_product_rows": [{k: row[k] for k in row.keys()} for row in new_products[:20]],
            "stock_event_rows": stock_events[:20],
            "keyword_alert_rows": keyword_alerts[:20],
        }

    def send_daily_summary(self, run_date: date | None = None) -> Sequence[str]:
        today = run_date or date.today()
        drops = self.store.get_price_drop_rank(run_date=today, limit=10)
        food_idx = self.store.get_daily_price_index(segment="food", days=7)
        elec_idx = self.store.get_daily_price_index(segment="electronics", days=7)
        brands = self.store.get_brand_dashboard(limit=5)
        quality = self.store.get_quality_report()

        lines = [f"[Costco TW Tracker] 08:00 Daily Summary ({today.isoformat()})"]
        lines.append(f"- Quality status: {quality['status']}")
        lines.append(f"- Total products: {quality['total_products']}")
        lines.append(f"- Unavailable products: {quality['unavailable_products']}")

        if drops:
            lines.append("Top drops today:")
            for row in drops[:5]:
                lines.append(f"- {row['name']}: -{row['drop_pct']:.1f}%")

        if food_idx:
            latest_food = food_idx[-1]
            lines.append(
                f"Food index latest avg: {latest_food['avg_price']:.2f} (count={latest_food['count']}, {latest_food['date']})"
            )
        if elec_idx:
            latest_elec = elec_idx[-1]
            lines.append(
                f"Electronics index latest avg: {latest_elec['avg_price']:.2f} "
                f"(count={latest_elec['count']}, {latest_elec['date']})"
            )

        if brands:
            lines.append("Top brands:")
            for row in brands:
                lines.append(f"- {row['brand']}: products={row['product_count']}, changed_7d={row['changed_skus_7d']}")

        if not self.notifier:
            return []
        return self._notify_with_cooldown(
            message="\n".join(lines),
            alert_key=f"daily_summary:{today.isoformat()}",
            cooldown_minutes=max(0, self.notifier.settings.summary_cooldown_minutes),
        )

    def _notify_with_cooldown(self, message: str, alert_key: str, cooldown_minutes: int) -> Sequence[str]:
        if not self.notifier:
            return []
        available = self.notifier.available_channels()
        if not available:
            return []
        msg_hash = hashlib.sha1(message.encode("utf-8")).hexdigest()
        allowed: list[str] = []
        for channel in available:
            blocked = self.store.is_alert_in_cooldown(
                alert_key=alert_key,
                channel=channel,
                cooldown_minutes=cooldown_minutes,
                message_hash=msg_hash,
            )
            if not blocked:
                allowed.append(channel)
        if not allowed:
            return []
        sent = self.notifier.notify(message, channels=allowed)
        for channel in sent:
            self.store.log_alert_dispatch(alert_key=alert_key, channel=channel, message_hash=msg_hash)
        return sent


def _slugify(text: str) -> str:
    cleaned = []
    for ch in text.lower():
        if ch.isalnum():
            cleaned.append(ch)
        else:
            cleaned.append("_")
    collapsed = "".join(cleaned).strip("_")
    while "__" in collapsed:
        collapsed = collapsed.replace("__", "_")
    return collapsed[:120] or "category"
