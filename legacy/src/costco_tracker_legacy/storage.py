from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

from .models import ProductSnapshot

FOOD_KEYWORDS = ("食品", "飲", "零食", "咖啡", "茶", "餅乾", "冷凍", "冷藏", "沖泡", "米", "麵")
ELECTRONICS_KEYWORDS = (
    "電子",
    "電腦",
    "手機",
    "平板",
    "電視",
    "耳機",
    "家電",
    "鍵盤",
    "滑鼠",
    "充電",
    "電",
)


@dataclass(slots=True)
class SaveResult:
    inserted_products: int = 0
    updated_products: int = 0
    inserted_prices: int = 0
    seen_skus: set[str] = field(default_factory=set)
    out_of_stock: int = 0
    restocked: int = 0


class SQLiteStore:
    def __init__(self, db_path: str | Path = "data/costco.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode = WAL;

            CREATE TABLE IF NOT EXISTS products (
              sku TEXT PRIMARY KEY,
              name TEXT NOT NULL,
              brand TEXT,
              category TEXT,
              product_url TEXT NOT NULL,
              image_url TEXT,
              first_seen_at TEXT NOT NULL,
              last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS price_history (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              sku TEXT NOT NULL,
              price REAL,
              currency TEXT,
              crawled_at TEXT NOT NULL,
              source_url TEXT NOT NULL,
              FOREIGN KEY(sku) REFERENCES products(sku),
              UNIQUE(sku, crawled_at, source_url)
            );

            CREATE INDEX IF NOT EXISTS idx_price_history_sku_time
            ON price_history(sku, crawled_at DESC);

            CREATE TABLE IF NOT EXISTS product_status (
              sku TEXT PRIMARY KEY,
              is_available INTEGER NOT NULL,
              last_checked_at TEXT NOT NULL,
              last_changed_at TEXT NOT NULL,
              FOREIGN KEY(sku) REFERENCES products(sku)
            );

            CREATE TABLE IF NOT EXISTS stock_history (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              sku TEXT NOT NULL,
              is_available INTEGER NOT NULL,
              crawled_at TEXT NOT NULL,
              source_url TEXT,
              FOREIGN KEY(sku) REFERENCES products(sku),
              UNIQUE(sku, is_available, crawled_at, source_url)
            );

            CREATE TABLE IF NOT EXISTS stock_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              sku TEXT NOT NULL,
              event_type TEXT NOT NULL,
              crawled_at TEXT NOT NULL,
              source_url TEXT,
              FOREIGN KEY(sku) REFERENCES products(sku),
              UNIQUE(sku, event_type, crawled_at)
            );

            CREATE TABLE IF NOT EXISTS keyword_subscriptions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              keyword TEXT NOT NULL UNIQUE,
              min_drop_pct REAL NOT NULL DEFAULT 0,
              min_drop_amount REAL NOT NULL DEFAULT 0,
              enabled INTEGER NOT NULL DEFAULT 1,
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS category_catalog (
              code TEXT PRIMARY KEY,
              name TEXT NOT NULL,
              count INTEGER,
              tags_json TEXT,
              discovered_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alert_dispatch_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              alert_key TEXT NOT NULL,
              channel TEXT NOT NULL,
              sent_at TEXT NOT NULL,
              message_hash TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_alert_dispatch_key_time
            ON alert_dispatch_log(alert_key, channel, sent_at DESC);
            """
        )
        self._ensure_column("products", "brand", "TEXT")
        self._ensure_column("products", "promo_start", "TEXT")
        self._ensure_column("products", "promo_end", "TEXT")
        self._ensure_column("products", "promo_discount", "REAL")
        self.conn.commit()

    def _ensure_column(self, table: str, column: str, column_type: str) -> None:
        cur = self.conn.cursor()
        cols = cur.execute(f"PRAGMA table_info({table})").fetchall()
        if any(col[1] == column for col in cols):
            return
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")

    def save_snapshots(self, snapshots: Iterable[ProductSnapshot]) -> SaveResult:
        result = SaveResult()
        cur = self.conn.cursor()
        for snap in snapshots:
            sku = (snap.sku or self._sku_from_url(snap.product_url) or "").strip()
            if not sku:
                continue
            result.seen_skus.add(sku)
            seen_time = snap.crawled_at.isoformat(timespec="seconds")
            brand = snap.brand or _derive_brand(snap.name)

            exists = cur.execute("SELECT sku FROM products WHERE sku = ?", (sku,)).fetchone()
            if exists:
                cur.execute(
                    """
                    UPDATE products
                    SET name = ?, brand = ?, category = ?, product_url = ?, image_url = ?,
                        promo_start = ?, promo_end = ?, promo_discount = ?,
                        last_seen_at = CASE WHEN last_seen_at > ? THEN last_seen_at ELSE ? END
                    WHERE sku = ?
                    """,
                    (
                        snap.name,
                        brand,
                        snap.category,
                        snap.product_url,
                        snap.image_url,
                        snap.promo_start,
                        snap.promo_end,
                        snap.promo_discount,
                        seen_time,
                        seen_time,
                        sku,
                    ),
                )
                result.updated_products += 1
            else:
                cur.execute(
                    """
                    INSERT INTO products
                    (sku, name, brand, category, product_url, image_url, promo_start, promo_end, promo_discount, first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sku,
                        snap.name,
                        brand,
                        snap.category,
                        snap.product_url,
                        snap.image_url,
                        snap.promo_start,
                        snap.promo_end,
                        snap.promo_discount,
                        seen_time,
                        seen_time,
                    ),
                )
                result.inserted_products += 1

            try:
                cur.execute(
                    """
                    INSERT INTO price_history (sku, price, currency, crawled_at, source_url)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        sku,
                        snap.price,
                        snap.currency,
                        seen_time,
                        snap.product_url,
                    ),
                )
                result.inserted_prices += 1
            except sqlite3.IntegrityError:
                pass

            event = self._set_stock_status(
                cur=cur,
                sku=sku,
                is_available=bool(snap.is_available),
                crawled_at=seen_time,
                source_url=snap.product_url,
            )
            if event == "restock":
                result.restocked += 1
            elif event == "out_of_stock":
                result.out_of_stock += 1

        self.conn.commit()
        return result

    def finalize_stock_for_category(
        self,
        category: str,
        seen_skus: set[str],
        crawled_at: datetime,
    ) -> tuple[int, int]:
        if not category:
            return 0, 0

        cur = self.conn.cursor()
        rows = cur.execute(
            """
            SELECT sku, product_url
            FROM products
            WHERE category = ?
            """,
            (category,),
        ).fetchall()

        out_of_stock = 0
        restocked = 0
        when = crawled_at.isoformat(timespec="seconds")
        for row in rows:
            sku = row["sku"]
            if sku in seen_skus:
                continue
            event = self._set_stock_status(
                cur=cur,
                sku=sku,
                is_available=False,
                crawled_at=when,
                source_url=row["product_url"],
            )
            if event == "out_of_stock":
                out_of_stock += 1
            elif event == "restock":
                restocked += 1

        self.conn.commit()
        return out_of_stock, restocked

    def _set_stock_status(
        self,
        cur: sqlite3.Cursor,
        sku: str,
        is_available: bool,
        crawled_at: str,
        source_url: str | None,
    ) -> str | None:
        status = cur.execute("SELECT is_available FROM product_status WHERE sku = ?", (sku,)).fetchone()
        current = 1 if is_available else 0
        event_type: str | None = None

        if status is None:
            cur.execute(
                """
                INSERT INTO product_status (sku, is_available, last_checked_at, last_changed_at)
                VALUES (?, ?, ?, ?)
                """,
                (sku, current, crawled_at, crawled_at),
            )
        else:
            previous = int(status["is_available"])
            if previous != current:
                event_type = "restock" if current else "out_of_stock"
                cur.execute(
                    """
                    UPDATE product_status
                    SET is_available = ?, last_checked_at = ?, last_changed_at = ?
                    WHERE sku = ?
                    """,
                    (current, crawled_at, crawled_at, sku),
                )
                cur.execute(
                    """
                    INSERT OR IGNORE INTO stock_events (sku, event_type, crawled_at, source_url)
                    VALUES (?, ?, ?, ?)
                    """,
                    (sku, event_type, crawled_at, source_url),
                )
            else:
                cur.execute(
                    """
                    UPDATE product_status
                    SET last_checked_at = ?
                    WHERE sku = ?
                    """,
                    (crawled_at, sku),
                )

        cur.execute(
            """
            INSERT OR IGNORE INTO stock_history (sku, is_available, crawled_at, source_url)
            VALUES (?, ?, ?, ?)
            """,
            (sku, current, crawled_at, source_url),
        )
        return event_type

    def get_latest_price(self, sku_or_url: str) -> sqlite3.Row | None:
        cur = self.conn.cursor()
        return cur.execute(
            """
            SELECT p.sku, p.name, p.brand, p.category, p.product_url, h.price, h.currency, h.crawled_at
            FROM products p
            JOIN price_history h ON p.sku = h.sku
            WHERE p.sku = ? OR p.product_url = ?
            ORDER BY h.crawled_at DESC
            LIMIT 1
            """,
            (sku_or_url, sku_or_url),
        ).fetchone()

    def count_latest_products(self) -> int:
        row = self.conn.execute(
            """
            WITH latest AS (
              SELECT sku, MAX(crawled_at) AS max_time
              FROM price_history
              GROUP BY sku
            )
            SELECT COUNT(*)
            FROM products p
            JOIN latest l ON p.sku = l.sku
            """
        ).fetchone()
        return int(row[0]) if row else 0

    def get_recent_samples(self, limit: int = 5) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT p.sku, p.name, MAX(h.crawled_at) AS fetched_at
            FROM products p
            JOIN price_history h ON h.sku = p.sku
            GROUP BY p.sku, p.name
            ORDER BY fetched_at DESC, p.sku ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [{k: row[k] for k in row.keys()} for row in rows]

    def export_latest_prices_csv(
        self,
        csv_path: str | Path,
        order_by: str = "name",
        descending: bool = False,
    ) -> Path:
        target = Path(csv_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self._fetch_latest_rows(order_by=order_by, descending=descending)

        with target.open("w", newline="", encoding="utf-8") as fp:
            writer = csv.writer(fp)
            fields = [
                "sku",
                "name",
                "brand",
                "category",
                "product_url",
                "image_url",
                "promo_start",
                "promo_end",
                "promo_discount",
                "price",
                "currency",
                "fetched_at",
                "is_available",
            ]
            writer.writerow(fields)
            for row in rows:
                writer.writerow([row[field] for field in fields])
        return target

    def export_latest_prices_json(
        self,
        json_path: str | Path,
        order_by: str = "name",
        descending: bool = False,
    ) -> Path:
        target = Path(json_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self._fetch_latest_rows(order_by=order_by, descending=descending)
        fields = [
            "sku",
            "name",
            "brand",
            "category",
            "product_url",
            "image_url",
            "promo_start",
            "promo_end",
            "promo_discount",
            "price",
            "currency",
            "fetched_at",
            "is_available",
        ]
        payload = [{field: row[field] for field in fields} for row in rows]
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def compare_yesterday_today(self, run_date: date | None = None) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        today = run_date or date.today()
        yesterday = date.fromordinal(today.toordinal() - 1)
        cur = self.conn.cursor()

        changes = cur.execute(
            """
            WITH daily AS (
              SELECT
                sku,
                DATE(crawled_at) AS d,
                price,
                currency,
                crawled_at,
                ROW_NUMBER() OVER (
                  PARTITION BY sku, DATE(crawled_at)
                  ORDER BY crawled_at DESC
                ) AS rn
              FROM price_history
            ),
            today AS (
              SELECT sku, price, currency, crawled_at
              FROM daily
              WHERE d = ? AND rn = 1
            ),
            yesterday AS (
              SELECT sku, price, currency, crawled_at
              FROM daily
              WHERE d = ? AND rn = 1
            )
            SELECT
              p.sku,
              p.name,
              p.brand,
              p.category,
              p.product_url,
              yesterday.price AS old_price,
              today.price AS new_price,
              COALESCE(today.currency, yesterday.currency) AS currency,
              yesterday.crawled_at AS old_time,
              today.crawled_at AS new_time
            FROM today
            JOIN yesterday USING (sku)
            JOIN products p ON p.sku = today.sku
            WHERE IFNULL(today.price, -1) <> IFNULL(yesterday.price, -1)
            ORDER BY p.name ASC
            """,
            (today.isoformat(), yesterday.isoformat()),
        ).fetchall()

        new_products = cur.execute(
            """
            SELECT sku, name, brand, category, product_url, first_seen_at
            FROM products
            WHERE DATE(first_seen_at) = ?
            ORDER BY name ASC
            """,
            (today.isoformat(),),
        ).fetchall()

        return changes, new_products

    def get_price_drop_rank(
        self,
        run_date: date | None = None,
        limit: int = 20,
        min_drop_pct: float = 0.0,
        min_drop_amount: float = 0.0,
    ) -> list[dict]:
        changes, _ = self.compare_yesterday_today(run_date=run_date)
        rows: list[dict] = []
        for row in changes:
            old_price = row["old_price"]
            new_price = row["new_price"]
            if old_price is None or new_price is None:
                continue
            delta = float(new_price) - float(old_price)
            if delta >= 0:
                continue
            drop_amount = abs(delta)
            drop_pct = (drop_amount / float(old_price) * 100.0) if float(old_price) > 0 else 0.0
            if drop_pct < min_drop_pct or drop_amount < min_drop_amount:
                continue
            rows.append(
                {
                    "sku": row["sku"],
                    "name": row["name"],
                    "brand": row["brand"],
                    "category": row["category"],
                    "product_url": row["product_url"],
                    "old_price": float(old_price),
                    "new_price": float(new_price),
                    "drop_amount": drop_amount,
                    "drop_pct": drop_pct,
                    "currency": row["currency"],
                }
            )

        rows.sort(key=lambda item: (item["drop_pct"], item["drop_amount"]), reverse=True)
        return rows[:limit]

    def get_new_product_tracking(self, days: int = 30, limit: int = 100) -> list[dict]:
        threshold = (date.today() - timedelta(days=days - 1)).isoformat()
        cur = self.conn.cursor()
        rows = cur.execute(
            """
            SELECT
              p.sku,
              p.name,
              p.brand,
              p.category,
              p.product_url,
              p.first_seen_at,
              (
                SELECT h.price
                FROM price_history h
                WHERE h.sku = p.sku
                ORDER BY h.crawled_at ASC
                LIMIT 1
              ) AS first_price,
              (
                SELECT h.price
                FROM price_history h
                WHERE h.sku = p.sku
                ORDER BY h.crawled_at DESC
                LIMIT 1
              ) AS latest_price,
              (
                SELECT MIN(h.price)
                FROM price_history h
                WHERE h.sku = p.sku AND h.price IS NOT NULL
              ) AS min_price,
              (
                SELECT MAX(h.price)
                FROM price_history h
                WHERE h.sku = p.sku AND h.price IS NOT NULL
              ) AS max_price,
              (
                SELECT COUNT(*)
                FROM price_history h
                WHERE h.sku = p.sku
              ) AS points
            FROM products p
            WHERE DATE(p.first_seen_at) >= ?
            ORDER BY p.first_seen_at DESC
            LIMIT ?
            """,
            (threshold, limit),
        ).fetchall()

        result = []
        for row in rows:
            first_price = row["first_price"]
            latest_price = row["latest_price"]
            delta = None
            delta_pct = None
            if first_price is not None and latest_price is not None:
                delta = float(latest_price) - float(first_price)
                delta_pct = (delta / float(first_price) * 100.0) if float(first_price) > 0 else None
            result.append(
                {
                    "sku": row["sku"],
                    "name": row["name"],
                    "brand": row["brand"],
                    "category": row["category"],
                    "product_url": row["product_url"],
                    "first_seen_at": row["first_seen_at"],
                    "first_price": first_price,
                    "latest_price": latest_price,
                    "min_price": row["min_price"],
                    "max_price": row["max_price"],
                    "price_delta": delta,
                    "price_delta_pct": delta_pct,
                    "points": row["points"],
                }
            )
        return result

    def get_stock_events(
        self,
        days: int = 7,
        event_type: str | None = None,
        limit: int = 200,
        *,
        run_date: date | None = None,
        now: datetime | None = None,
    ) -> list[dict]:
        cur = self.conn.cursor()
        params: list = []
        if run_date is not None:
            day_start = run_date.isoformat()
            next_day = (run_date + timedelta(days=1)).isoformat()
            where = "WHERE e.crawled_at >= ? AND e.crawled_at < ?"
            params.extend([day_start, next_day])
        else:
            reference_now = now if now is not None else datetime.now()
            since = (reference_now - timedelta(days=days)).isoformat(timespec="seconds")
            where = "WHERE e.crawled_at >= ?"
            params.append(since)
        if event_type:
            where += " AND e.event_type = ?"
            params.append(event_type)
        params.append(limit)
        rows = cur.execute(
            f"""
            SELECT e.sku, p.name, p.brand, p.category, p.product_url, e.event_type, e.crawled_at
            FROM stock_events e
            JOIN products p ON p.sku = e.sku
            {where}
            ORDER BY e.crawled_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [{k: row[k] for k in row.keys()} for row in rows]

    def get_daily_price_index(self, segment: str = "all", days: int = 30) -> list[dict]:
        since = (date.today() - timedelta(days=days - 1)).isoformat()
        rows = self.conn.execute(
            """
            SELECT DATE(h.crawled_at) AS d, p.category, h.price
            FROM price_history h
            JOIN products p ON p.sku = h.sku
            WHERE DATE(h.crawled_at) >= ? AND h.price IS NOT NULL
            ORDER BY d ASC
            """,
            (since,),
        ).fetchall()

        keywords = _segment_keywords(segment)
        buckets: dict[str, list[float]] = {}
        for row in rows:
            category = row["category"] or ""
            if keywords and not any(k in category for k in keywords):
                continue
            buckets.setdefault(row["d"], []).append(float(row["price"]))

        output = []
        for d in sorted(buckets.keys()):
            prices = buckets[d]
            output.append(
                {
                    "date": d,
                    "avg_price": sum(prices) / len(prices),
                    "min_price": min(prices),
                    "max_price": max(prices),
                    "count": len(prices),
                    "segment": segment,
                }
            )
        return output

    def get_electronics_monitor(self, days: int = 30, limit: int = 30) -> list[dict]:
        since = (date.today() - timedelta(days=days - 1)).isoformat()
        rows = self.conn.execute(
            """
            SELECT p.sku, p.name, p.brand, p.category, p.product_url, h.price
            FROM price_history h
            JOIN products p ON p.sku = h.sku
            WHERE DATE(h.crawled_at) >= ? AND h.price IS NOT NULL
            ORDER BY h.crawled_at ASC
            """,
            (since,),
        ).fetchall()

        buckets: dict[str, dict] = {}
        for row in rows:
            category = row["category"] or ""
            if not any(k in category for k in ELECTRONICS_KEYWORDS):
                continue
            sku = row["sku"]
            buckets.setdefault(
                sku,
                {
                    "sku": sku,
                    "name": row["name"],
                    "brand": row["brand"],
                    "category": row["category"],
                    "product_url": row["product_url"],
                    "prices": [],
                },
            )
            buckets[sku]["prices"].append(float(row["price"]))

        out = []
        for item in buckets.values():
            prices = item.pop("prices")
            min_price = min(prices)
            max_price = max(prices)
            avg_price = sum(prices) / len(prices)
            volatility_pct = ((max_price - min_price) / min_price * 100.0) if min_price > 0 and len(prices) > 1 else 0.0
            out.append(
                {
                    **item,
                    "min_price": min_price,
                    "max_price": max_price,
                    "avg_price": avg_price,
                    "points": len(prices),
                    "volatility_pct": volatility_pct,
                }
            )
        out.sort(key=lambda x: x["volatility_pct"], reverse=True)
        return out[:limit]

    def get_brand_dashboard(self, limit: int = 20) -> list[dict]:
        latest_rows = self._fetch_latest_rows(order_by="name", descending=False)
        buckets: dict[str, dict] = {}
        for row in latest_rows:
            brand = row["brand"] or _derive_brand(row["name"])
            if not brand:
                brand = "(Unknown)"
            data = buckets.setdefault(
                brand,
                {
                    "brand": brand,
                    "product_count": 0,
                    "priced_count": 0,
                    "price_sum": 0.0,
                    "min_price": None,
                    "max_price": None,
                },
            )
            data["product_count"] += 1
            price = row["price"]
            if price is not None:
                price = float(price)
                data["priced_count"] += 1
                data["price_sum"] += price
                data["min_price"] = price if data["min_price"] is None else min(data["min_price"], price)
                data["max_price"] = price if data["max_price"] is None else max(data["max_price"], price)

        rows = self.conn.execute(
            """
            SELECT p.brand, COUNT(DISTINCT p.sku) AS changed_skus_7d
            FROM products p
            JOIN (
              SELECT sku
              FROM price_history
              WHERE DATE(crawled_at) >= DATE('now', '-7 day')
              GROUP BY sku
              HAVING COUNT(DISTINCT price) > 1
            ) x ON x.sku = p.sku
            GROUP BY p.brand
            """
        ).fetchall()
        changed_map = {row["brand"] or "(Unknown)": row["changed_skus_7d"] for row in rows}

        result = []
        for item in buckets.values():
            avg_price = item["price_sum"] / item["priced_count"] if item["priced_count"] else None
            result.append(
                {
                    "brand": item["brand"],
                    "product_count": item["product_count"],
                    "avg_price": avg_price,
                    "min_price": item["min_price"],
                    "max_price": item["max_price"],
                    "changed_skus_7d": int(changed_map.get(item["brand"], 0)),
                }
            )
        result.sort(key=lambda x: (x["product_count"], x["changed_skus_7d"]), reverse=True)
        return result[:limit]

    def add_keyword_subscription(self, keyword: str, min_drop_pct: float = 0, min_drop_amount: float = 0) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT INTO keyword_subscriptions (keyword, min_drop_pct, min_drop_amount, enabled, created_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(keyword) DO UPDATE SET
              min_drop_pct = excluded.min_drop_pct,
              min_drop_amount = excluded.min_drop_amount,
              enabled = 1
            """,
            (keyword.strip(), float(min_drop_pct), float(min_drop_amount), now),
        )
        self.conn.commit()

    def list_keyword_subscriptions(self, enabled_only: bool = False) -> list[dict]:
        query = "SELECT id, keyword, min_drop_pct, min_drop_amount, enabled, created_at FROM keyword_subscriptions"
        params: tuple = ()
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY keyword"
        rows = self.conn.execute(query, params).fetchall()
        return [{k: row[k] for k in row.keys()} for row in rows]

    def remove_keyword_subscription(self, keyword_or_id: str) -> int:
        if keyword_or_id.isdigit():
            cur = self.conn.execute("DELETE FROM keyword_subscriptions WHERE id = ?", (int(keyword_or_id),))
        else:
            cur = self.conn.execute("DELETE FROM keyword_subscriptions WHERE keyword = ?", (keyword_or_id,))
        self.conn.commit()
        return cur.rowcount

    def set_keyword_subscription_enabled(self, keyword_or_id: str, enabled: bool) -> int:
        if keyword_or_id.isdigit():
            cur = self.conn.execute(
                "UPDATE keyword_subscriptions SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, int(keyword_or_id)),
            )
        else:
            cur = self.conn.execute(
                "UPDATE keyword_subscriptions SET enabled = ? WHERE keyword = ?",
                (1 if enabled else 0, keyword_or_id),
            )
        self.conn.commit()
        return cur.rowcount

    def log_alert_dispatch(
        self,
        alert_key: str,
        channel: str,
        message_hash: str | None = None,
        sent_at: str | None = None,
    ) -> None:
        when = sent_at or datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT INTO alert_dispatch_log (alert_key, channel, sent_at, message_hash)
            VALUES (?, ?, ?, ?)
            """,
            (alert_key, channel, when, message_hash),
        )
        self.conn.commit()

    def is_alert_in_cooldown(
        self,
        alert_key: str,
        channel: str,
        cooldown_minutes: int,
        message_hash: str | None = None,
    ) -> bool:
        since = (datetime.now() - timedelta(minutes=max(0, cooldown_minutes))).isoformat(timespec="seconds")
        if message_hash:
            row = self.conn.execute(
                """
                SELECT 1
                FROM alert_dispatch_log
                WHERE alert_key = ? AND channel = ? AND sent_at >= ? AND message_hash = ?
                LIMIT 1
                """,
                (alert_key, channel, since, message_hash),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT 1
                FROM alert_dispatch_log
                WHERE alert_key = ? AND channel = ? AND sent_at >= ?
                LIMIT 1
                """,
                (alert_key, channel, since),
            ).fetchone()
        return row is not None

    def list_alert_dispatch(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT id, alert_key, channel, sent_at, message_hash
            FROM alert_dispatch_log
            ORDER BY sent_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [{k: row[k] for k in row.keys()} for row in rows]

    def cleanup_alert_dispatch(self, older_than_days: int = 30) -> int:
        threshold = (datetime.now() - timedelta(days=max(0, older_than_days))).isoformat(timespec="seconds")
        cur = self.conn.execute("DELETE FROM alert_dispatch_log WHERE sent_at < ?", (threshold,))
        self.conn.commit()
        return cur.rowcount

    def get_historical_lows(
        self,
        segment: str = "all",
        limit: int = 50,
        only_new_lows: bool = False,
    ) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT p.sku, p.name, p.brand, p.category, p.product_url, h.price, h.currency, h.crawled_at
            FROM price_history h
            JOIN products p ON p.sku = h.sku
            WHERE h.price IS NOT NULL
            ORDER BY p.sku ASC, h.crawled_at ASC
            """
        ).fetchall()

        keywords = _segment_keywords(segment)
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            category = row["category"] or ""
            if keywords and not any(k in category for k in keywords):
                continue
            grouped.setdefault(row["sku"], []).append(row)

        output = []
        for sku, series in grouped.items():
            if not series:
                continue
            latest = series[-1]
            prices = [float(item["price"]) for item in series]
            historical_low = min(prices)
            previous_prices = prices[:-1]
            previous_low = min(previous_prices) if previous_prices else None
            latest_price = float(latest["price"])
            is_new_low = previous_low is not None and latest_price < (previous_low - 1e-9)
            if only_new_lows and not is_new_low:
                continue

            vs_prev_low_pct = None
            if previous_low and previous_low > 0:
                vs_prev_low_pct = (latest_price - previous_low) / previous_low * 100.0

            output.append(
                {
                    "sku": sku,
                    "name": latest["name"],
                    "brand": latest["brand"],
                    "category": latest["category"],
                    "product_url": latest["product_url"],
                    "latest_price": latest_price,
                    "historical_low": historical_low,
                    "previous_low": previous_low,
                    "currency": latest["currency"],
                    "latest_at": latest["crawled_at"],
                    "points": len(series),
                    "is_new_low": bool(is_new_low and latest_price <= historical_low + 1e-9),
                    "is_first_observation": previous_low is None,
                    "vs_previous_low_pct": vs_prev_low_pct,
                }
            )
        output.sort(
            key=lambda x: (
                0 if x["is_new_low"] else 1,
                x["vs_previous_low_pct"] if x["vs_previous_low_pct"] is not None else 9999,
                x["latest_price"],
            )
        )
        return output[:limit]

    def get_unit_price_report(self, segment: str = "all", limit: int = 100) -> list[dict]:
        latest = self._fetch_latest_rows(order_by="name", descending=False)
        keywords = _segment_keywords(segment)
        output: list[dict] = []
        for row in latest:
            category = row["category"] or ""
            if keywords and not any(k in category for k in keywords):
                continue
            if row["price"] is None:
                continue
            unit_meta = _parse_pack_quantity(row["name"] or "")
            if not unit_meta:
                continue

            price = float(row["price"])
            quantity = unit_meta["quantity"]
            if quantity <= 0:
                continue
            unit_type = unit_meta["unit_type"]
            if unit_type == "mass_g":
                metric = price / quantity * 100.0
                metric_label = "per_100g"
            elif unit_type == "volume_ml":
                metric = price / quantity * 1000.0
                metric_label = "per_L"
            else:
                metric = price / quantity
                metric_label = "per_item"

            output.append(
                {
                    "sku": row["sku"],
                    "name": row["name"],
                    "category": row["category"],
                    "product_url": row["product_url"],
                    "price": price,
                    "currency": row["currency"],
                    "fetched_at": row["fetched_at"],
                    "is_available": int(row["is_available"]),
                    "quantity": quantity,
                    "unit_type": unit_type,
                    "quantity_text": unit_meta["quantity_text"],
                    "unit_price": metric,
                    "unit_price_label": metric_label,
                }
            )
        output.sort(key=lambda x: x["unit_price"], reverse=True)
        return output[:limit]

    def get_promo_windows(
        self,
        days: int = 14,
        segment: str = "all",
        include_ended: bool = False,
        limit: int = 200,
    ) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT sku, name, brand, category, product_url, promo_start, promo_end, promo_discount
            FROM products
            WHERE promo_start IS NOT NULL OR promo_end IS NOT NULL
            ORDER BY promo_end ASC, sku ASC
            """
        ).fetchall()
        today = date.today()
        keywords = _segment_keywords(segment)
        output: list[dict] = []
        for row in rows:
            category = row["category"] or ""
            if keywords and not any(k in category for k in keywords):
                continue
            start_dt = _parse_iso_date(row["promo_start"])
            end_dt = _parse_iso_date(row["promo_end"])
            if start_dt and today < start_dt:
                status = "upcoming"
            elif end_dt and today > end_dt:
                status = "ended"
            else:
                status = "active"
            days_left = (end_dt - today).days if end_dt else None
            if status == "ended" and not include_ended:
                continue
            if status != "ended" and days_left is not None and days_left > days:
                continue
            output.append(
                {
                    "sku": row["sku"],
                    "name": row["name"],
                    "brand": row["brand"],
                    "category": row["category"],
                    "product_url": row["product_url"],
                    "promo_start": row["promo_start"],
                    "promo_end": row["promo_end"],
                    "promo_discount": row["promo_discount"],
                    "status": status,
                    "days_left": days_left,
                }
            )
        output.sort(key=lambda x: (x["days_left"] if x["days_left"] is not None else 9999, x["name"]))
        return output[:limit]

    def get_price_forecast(
        self,
        days_ahead: int = 7,
        lookback_days: int = 45,
        segment: str = "all",
        limit: int = 50,
    ) -> list[dict]:
        grouped = self._load_price_series(
            lookback_days=lookback_days,
            segment=segment,
            use_daily=True,
        )

        output: list[dict] = []
        for sku, series in grouped.items():
            if len(series) < 2:
                continue
            prices = [float(item["price"]) for item in series]
            model = _select_forecast_model(prices, days_ahead=max(1, days_ahead), min_train_points=3)
            forecast = _forecast_with_model(
                prices,
                days_ahead=max(1, days_ahead),
                model=model,
                min_train_points=3,
            )
            latest_price = prices[-1]
            forecast_pct = ((forecast - latest_price) / latest_price * 100.0) if latest_price > 0 else 0.0
            volatility = _coefficient_of_variation(prices)
            backtest_mape, backtest_samples = _rolling_backtest_mape(
                prices,
                days_ahead=max(1, days_ahead),
                model=model,
                min_train_points=3,
            )
            error_factor = 0.0 if backtest_mape is None else min(1.0, backtest_mape / 100.0)
            confidence = max(
                0.1,
                min(0.95, (1.0 - error_factor) * 0.75 + (len(prices) / 20.0) * 0.2 + (1.0 - min(1.0, volatility)) * 0.05),
            )
            trend = "up" if forecast_pct > 1.0 else "down" if forecast_pct < -1.0 else "flat"
            last = series[-1]
            output.append(
                {
                    "sku": sku,
                    "name": last["name"],
                    "brand": last["brand"],
                    "category": last["category"],
                    "product_url": last["product_url"],
                    "latest_date": last["d"],
                    "latest_price": latest_price,
                    "forecast_days": days_ahead,
                    "forecast_price": forecast,
                    "forecast_change_pct": forecast_pct,
                    "trend": trend,
                    "points": len(prices),
                    "confidence": confidence,
                    "model": model,
                    "backtest_mape": backtest_mape,
                    "backtest_samples": backtest_samples,
                }
            )
        output.sort(key=lambda x: abs(x["forecast_change_pct"]), reverse=True)
        return output[:limit]

    def backtest_price_forecast(
        self,
        days_ahead: int = 1,
        lookback_days: int = 60,
        segment: str = "all",
        min_train_points: int = 3,
        use_daily: bool = False,
        max_skus: int | None = None,
    ) -> dict:
        grouped = self._load_price_series(
            lookback_days=lookback_days,
            segment=segment,
            use_daily=use_daily,
        )
        sku_items = list(grouped.items())
        if max_skus is not None and max_skus > 0:
            sku_items = sku_items[:max_skus]

        all_errors: list[float] = []
        per_sku: list[dict] = []
        model_counter: Counter[str] = Counter()
        for sku, series in sku_items:
            prices = [float(item["price"]) for item in series]
            if len(prices) < (min_train_points + max(1, days_ahead)):
                continue
            model = _select_forecast_model(
                prices,
                days_ahead=max(1, days_ahead),
                min_train_points=max(2, min_train_points),
            )
            sku_mape, samples = _rolling_backtest_mape(
                prices,
                days_ahead=max(1, days_ahead),
                model=model,
                min_train_points=max(2, min_train_points),
            )
            if sku_mape is None or samples == 0:
                continue
            model_counter[model] += 1
            all_errors.append(sku_mape)
            last = series[-1]
            per_sku.append(
                {
                    "sku": sku,
                    "name": last["name"],
                    "category": last["category"],
                    "points": len(prices),
                    "model": model,
                    "mape": sku_mape,
                    "samples": samples,
                }
            )

        weighted_sum = 0.0
        total_samples = 0
        for row in per_sku:
            weighted_sum += row["mape"] * row["samples"]
            total_samples += row["samples"]
        overall_mape = (weighted_sum / total_samples) if total_samples else None

        per_sku.sort(key=lambda x: x["mape"])
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "days_ahead": max(1, days_ahead),
            "lookback_days": max(1, lookback_days),
            "segment": segment,
            "min_train_points": max(2, min_train_points),
            "use_daily": bool(use_daily),
            "sku_count": len(per_sku),
            "sample_count": total_samples,
            "overall_mape": overall_mape,
            "target_mape_lt_15": bool(overall_mape is not None and overall_mape < 15.0),
            "model_distribution": dict(model_counter),
            "best_skus": per_sku[:10],
            "worst_skus": sorted(per_sku, key=lambda x: x["mape"], reverse=True)[:10],
        }

    def _load_price_series(
        self,
        lookback_days: int,
        segment: str,
        use_daily: bool,
    ) -> dict[str, list[sqlite3.Row]]:
        since = (date.today() - timedelta(days=max(1, lookback_days))).isoformat()
        if use_daily:
            rows = self.conn.execute(
                """
                WITH ranked AS (
                  SELECT
                    h.sku, DATE(h.crawled_at) AS d, h.price,
                    p.name, p.brand, p.category, p.product_url,
                    ROW_NUMBER() OVER (
                      PARTITION BY h.sku, DATE(h.crawled_at)
                      ORDER BY h.crawled_at DESC
                    ) AS rn
                  FROM price_history h
                  JOIN products p ON p.sku = h.sku
                  WHERE h.price IS NOT NULL AND DATE(h.crawled_at) >= ?
                )
                SELECT sku, d, price, name, brand, category, product_url
                FROM ranked
                WHERE rn = 1
                ORDER BY sku ASC, d ASC
                """,
                (since,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT h.sku, h.crawled_at AS d, h.price, p.name, p.brand, p.category, p.product_url
                FROM price_history h
                JOIN products p ON p.sku = h.sku
                WHERE h.price IS NOT NULL AND DATE(h.crawled_at) >= ?
                ORDER BY h.sku ASC, h.crawled_at ASC
                """,
                (since,),
            ).fetchall()

        keywords = _segment_keywords(segment)
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            category = row["category"] or ""
            if keywords and not any(k in category for k in keywords):
                continue
            grouped.setdefault(row["sku"], []).append(row)
        return grouped

    def get_category_seasonality(
        self,
        years: int = 2,
        segment: str = "all",
        limit: int = 20,
    ) -> list[dict]:
        since = (date.today() - timedelta(days=max(1, years) * 365)).isoformat()
        rows = self.conn.execute(
            """
            SELECT p.category, STRFTIME('%m', h.crawled_at) AS month, AVG(h.price) AS avg_price, COUNT(*) AS points
            FROM price_history h
            JOIN products p ON p.sku = h.sku
            WHERE h.price IS NOT NULL AND DATE(h.crawled_at) >= ?
            GROUP BY p.category, month
            """,
            (since,),
        ).fetchall()
        keywords = _segment_keywords(segment)
        buckets: dict[str, dict[str, list[float]]] = {}
        point_map: dict[str, int] = {}
        for row in rows:
            category = row["category"] or "(Unknown)"
            if keywords and not any(k in category for k in keywords):
                continue
            month = row["month"] or "00"
            avg = float(row["avg_price"])
            buckets.setdefault(category, {}).setdefault(month, []).append(avg)
            point_map[category] = point_map.get(category, 0) + int(row["points"] or 0)

        output: list[dict] = []
        for category, month_map in buckets.items():
            monthly_avg = {month: sum(vals) / len(vals) for month, vals in month_map.items()}
            if not monthly_avg:
                continue
            overall = sum(monthly_avg.values()) / len(monthly_avg)
            indexed = {month: (value / overall if overall > 0 else 0.0) for month, value in monthly_avg.items()}
            peak_month = max(indexed.items(), key=lambda x: x[1])[0]
            trough_month = min(indexed.items(), key=lambda x: x[1])[0]
            strength = indexed[peak_month] - indexed[trough_month]
            output.append(
                {
                    "category": category,
                    "overall_avg": overall,
                    "peak_month": peak_month,
                    "peak_index": indexed[peak_month],
                    "trough_month": trough_month,
                    "trough_index": indexed[trough_month],
                    "seasonality_strength": strength,
                    "months_covered": len(indexed),
                    "points": point_map.get(category, 0),
                    "monthly_index": indexed,
                }
            )
        output.sort(key=lambda x: (x["seasonality_strength"], x["points"]), reverse=True)
        return output[:limit]

    def get_keyword_performance(self, days: int = 30, limit: int = 20) -> list[dict]:
        since = (date.today() - timedelta(days=max(1, days) - 1)).isoformat()
        subs = self.list_keyword_subscriptions(enabled_only=False)
        if not subs:
            return []

        drop_rows = self.conn.execute(
            """
            WITH ordered AS (
              SELECT
                h.sku,
                h.crawled_at,
                h.price,
                LAG(h.price) OVER (PARTITION BY h.sku ORDER BY h.crawled_at ASC) AS prev_price
              FROM price_history h
            )
            SELECT
              o.sku, o.crawled_at, o.prev_price, o.price AS new_price,
              p.name, p.category, p.product_url
            FROM ordered o
            JOIN products p ON p.sku = o.sku
            WHERE o.prev_price IS NOT NULL
              AND o.price IS NOT NULL
              AND o.price < o.prev_price
              AND DATE(o.crawled_at) >= ?
            """,
            (since,),
        ).fetchall()
        new_rows = self.conn.execute(
            """
            SELECT sku, name, category, product_url, first_seen_at
            FROM products
            WHERE DATE(first_seen_at) >= ?
            """,
            (since,),
        ).fetchall()

        result: list[dict] = []
        for sub in subs:
            keyword = str(sub["keyword"]).strip().lower()
            drop_hits = 0
            new_hits = 0
            drop_amount_total = 0.0
            drop_pct_total = 0.0
            for row in drop_rows:
                name = str(row["name"] or "")
                if keyword not in name.lower():
                    continue
                old_price = float(row["prev_price"])
                new_price = float(row["new_price"])
                amount = old_price - new_price
                pct = (amount / old_price * 100.0) if old_price > 0 else 0.0
                drop_hits += 1
                drop_amount_total += amount
                drop_pct_total += pct
            for row in new_rows:
                name = str(row["name"] or "")
                if keyword in name.lower():
                    new_hits += 1

            avg_drop_pct = (drop_pct_total / drop_hits) if drop_hits else 0.0
            score = drop_amount_total + new_hits * 20.0 + drop_hits * 8.0
            result.append(
                {
                    "keyword": sub["keyword"],
                    "enabled": bool(sub["enabled"]),
                    "drop_hits": drop_hits,
                    "new_hits": new_hits,
                    "drop_amount_total": drop_amount_total,
                    "avg_drop_pct": avg_drop_pct,
                    "performance_score": score,
                    "window_days": days,
                }
            )
        result.sort(key=lambda x: (x["performance_score"], x["drop_hits"]), reverse=True)
        return result[:limit]

    def get_price_date_coverage(self, days: int = 30) -> list[dict]:
        since = (date.today() - timedelta(days=max(1, days) - 1)).isoformat()
        rows = self.conn.execute(
            """
            SELECT DATE(crawled_at) AS d, COUNT(*) AS points, COUNT(DISTINCT sku) AS skus
            FROM price_history
            WHERE DATE(crawled_at) >= ?
            GROUP BY d
            ORDER BY d ASC
            """,
            (since,),
        ).fetchall()
        return [{"date": row["d"], "points": int(row["points"]), "skus": int(row["skus"])} for row in rows]

    def get_missing_price_dates(self, days: int = 30) -> list[str]:
        coverage = {row["date"] for row in self.get_price_date_coverage(days=days)}
        out: list[str] = []
        for diff in range(max(1, days)):
            d = (date.today() - timedelta(days=(days - 1 - diff))).isoformat()
            if d not in coverage:
                out.append(d)
        return out

    def match_keyword_alerts(self, changes: Sequence, new_products: Sequence, limit: int = 100) -> list[dict]:
        subs = self.list_keyword_subscriptions(enabled_only=True)
        if not subs:
            return []

        results: list[dict] = []
        for sub in subs:
            keyword = str(sub["keyword"]).strip().lower()
            min_pct = float(sub["min_drop_pct"])
            min_amount = float(sub["min_drop_amount"])

            for row in changes:
                name = str(row["name"])
                if keyword not in name.lower():
                    continue
                old_price = row["old_price"]
                new_price = row["new_price"]
                if old_price is None or new_price is None:
                    continue
                delta = float(new_price) - float(old_price)
                if delta >= 0:
                    continue
                drop_amount = abs(delta)
                drop_pct = (drop_amount / float(old_price) * 100.0) if float(old_price) > 0 else 0.0
                if drop_amount < min_amount or drop_pct < min_pct:
                    continue
                results.append(
                    {
                        "keyword": sub["keyword"],
                        "kind": "price_drop",
                        "sku": row["sku"],
                        "name": row["name"],
                        "product_url": row["product_url"],
                        "drop_amount": drop_amount,
                        "drop_pct": drop_pct,
                    }
                )

            for row in new_products:
                name = str(row["name"])
                if keyword not in name.lower():
                    continue
                results.append(
                    {
                        "keyword": sub["keyword"],
                        "kind": "new_product",
                        "sku": row["sku"],
                        "name": row["name"],
                        "product_url": row["product_url"],
                    }
                )

        results.sort(key=lambda x: (x["keyword"], x["kind"], x.get("drop_pct", 0)), reverse=True)
        return results[:limit]

    def upsert_category_catalog(self, rows: Sequence[dict]) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        count = 0
        for row in rows:
            code = str(row.get("code") or "").strip()
            name = str(row.get("name") or "").strip()
            if not code or not name:
                continue
            tags_json = json.dumps(row.get("tags", []), ensure_ascii=False)
            self.conn.execute(
                """
                INSERT INTO category_catalog (code, name, count, tags_json, discovered_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                  name = excluded.name,
                  count = excluded.count,
                  tags_json = excluded.tags_json,
                  discovered_at = excluded.discovered_at
                """,
                (code, name, int(row.get("count") or 0), tags_json, now),
            )
            count += 1
        self.conn.commit()
        return count

    def get_category_catalog(self, tag: str | None = None, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT code, name, count, tags_json, discovered_at
            FROM category_catalog
            ORDER BY count DESC, discovered_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        result = []
        for row in rows:
            tags = json.loads(row["tags_json"] or "[]")
            if tag and tag not in tags:
                continue
            result.append(
                {
                    "code": row["code"],
                    "name": row["name"],
                    "count": row["count"],
                    "tags": tags,
                    "discovered_at": row["discovered_at"],
                }
            )
        return result

    def get_quality_report(self, stale_days: int = 14) -> dict:
        latest = self._fetch_latest_rows(order_by="name", descending=False)
        total = len(latest)
        null_price = sum(1 for row in latest if row["price"] is None)
        no_category = sum(1 for row in latest if not row["category"])
        cat_buckets: dict[str, dict[str, int]] = {}
        for row in latest:
            category = row["category"] or "(Unknown)"
            bucket = cat_buckets.setdefault(category, {"total": 0, "null_price": 0})
            bucket["total"] += 1
            if row["price"] is None:
                bucket["null_price"] += 1
        top_null_categories = []
        for category, item in cat_buckets.items():
            total_c = item["total"]
            null_c = item["null_price"]
            top_null_categories.append(
                {
                    "category": category,
                    "total": total_c,
                    "null_price": null_c,
                    "null_ratio": (null_c / total_c) if total_c else 0.0,
                }
            )
        top_null_categories.sort(key=lambda x: (x["null_ratio"], x["null_price"]), reverse=True)

        duplicate_url = self.conn.execute(
            """
            SELECT COUNT(*) AS c
            FROM (
              SELECT product_url
              FROM products
              GROUP BY product_url
              HAVING COUNT(*) > 1
            ) t
            """
        ).fetchone()[0]

        stale_since = (datetime.now() - timedelta(days=stale_days)).isoformat(timespec="seconds")
        stale_count = self.conn.execute(
            "SELECT COUNT(*) FROM products WHERE last_seen_at < ?",
            (stale_since,),
        ).fetchone()[0]

        unavailable_count = self.conn.execute(
            "SELECT COUNT(*) FROM product_status WHERE is_available = 0"
        ).fetchone()[0]

        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "total_products": total,
            "latest_null_price": null_price,
            "latest_null_price_ratio": (null_price / total) if total else 0,
            "missing_category": no_category,
            "duplicate_url_groups": duplicate_url,
            "stale_products": stale_count,
            "unavailable_products": unavailable_count,
            "top_null_price_categories": top_null_categories[:5],
            "status": "WARN"
            if (duplicate_url > 0 or (total and null_price / total > 0.15) or stale_count > 200)
            else "OK",
        }

    def get_category_insights(self, segment: str = "all", limit: int = 30) -> list[dict]:
        latest = self._fetch_latest_rows(order_by="name", descending=False)
        keywords = _segment_keywords(segment)

        buckets: dict[str, dict] = {}
        for row in latest:
            category = row["category"] or "(Unknown)"
            if keywords and not any(k in category for k in keywords):
                continue
            item = buckets.setdefault(
                category,
                {
                    "category": category,
                    "product_count": 0,
                    "priced_count": 0,
                    "price_sum": 0.0,
                    "null_price_count": 0,
                    "unavailable_count": 0,
                },
            )
            item["product_count"] += 1
            if int(row["is_available"]) == 0:
                item["unavailable_count"] += 1
            price = row["price"]
            if price is None:
                item["null_price_count"] += 1
            else:
                item["priced_count"] += 1
                item["price_sum"] += float(price)

        change_rows = self.conn.execute(
            """
            SELECT p.category, COUNT(DISTINCT p.sku) AS changed_skus_7d
            FROM products p
            JOIN (
              SELECT sku
              FROM price_history
              WHERE DATE(crawled_at) >= DATE('now', '-7 day')
              GROUP BY sku
              HAVING COUNT(DISTINCT price) > 1
            ) c ON c.sku = p.sku
            GROUP BY p.category
            """
        ).fetchall()
        changed_map = {row["category"] or "(Unknown)": int(row["changed_skus_7d"]) for row in change_rows}

        output = []
        for item in buckets.values():
            avg_price = item["price_sum"] / item["priced_count"] if item["priced_count"] else None
            output.append(
                {
                    "category": item["category"],
                    "product_count": item["product_count"],
                    "avg_price": avg_price,
                    "null_price_ratio": item["null_price_count"] / item["product_count"]
                    if item["product_count"]
                    else 0.0,
                    "unavailable_count": item["unavailable_count"],
                    "changed_skus_7d": changed_map.get(item["category"], 0),
                }
            )
        output.sort(key=lambda x: x["product_count"], reverse=True)
        return output[:limit]

    def suggest_watch_keywords(self, segment: str = "all", limit: int = 20) -> list[dict]:
        latest = self._fetch_latest_rows(order_by="name", descending=False)
        keywords = _segment_keywords(segment)

        token_counter: Counter[str] = Counter()
        for row in latest:
            category = row["category"] or ""
            if keywords and not any(k in category for k in keywords):
                continue
            name = (row["name"] or "").strip()
            tokens = _tokenize_name(name)
            token_counter.update(tokens)

        suggestions = []
        for token, count in token_counter.most_common(limit * 4):
            if len(token) <= 1:
                continue
            suggestions.append({"keyword": token, "hit_count": count, "segment": segment})
            if len(suggestions) >= limit:
                break
        return suggestions

    def _fetch_latest_rows(self, order_by: str, descending: bool) -> list[sqlite3.Row]:
        order_map = {
            "sku": "p.sku",
            "name": "p.name",
            "brand": "p.brand",
            "category": "p.category",
            "price": "h.price",
            "fetched_at": "h.crawled_at",
            "availability": "s.is_available",
        }
        order_expr = order_map.get(order_by, "p.name")
        direction = "DESC" if descending else "ASC"
        if order_by == "price":
            order_clause = f"h.price IS NULL ASC, {order_expr} {direction}"
        else:
            order_clause = f"{order_expr} {direction}"
        query = f"""
            WITH latest AS (
              SELECT sku, MAX(crawled_at) AS max_time
              FROM price_history
              GROUP BY sku
            )
            SELECT p.sku, p.name, p.brand, p.category, p.product_url, p.image_url,
                   p.promo_start, p.promo_end, p.promo_discount,
                   h.price, h.currency, h.crawled_at AS fetched_at,
                   COALESCE(s.is_available, 1) AS is_available
            FROM products p
            JOIN latest l ON p.sku = l.sku
            JOIN price_history h ON h.sku = l.sku AND h.crawled_at = l.max_time
            LEFT JOIN product_status s ON s.sku = p.sku
            ORDER BY {order_clause}
        """
        return self.conn.execute(query).fetchall()

    @staticmethod
    def _sku_from_url(url: str) -> str | None:
        last_token = url.rstrip("/").split("/")[-1]
        if "." in last_token:
            last_token = last_token.split(".", 1)[0]
        digits = "".join(ch for ch in last_token if ch.isdigit())
        return digits if len(digits) >= 4 else None



def _derive_brand(name: str) -> str | None:
    token = (name or "").strip().split(" ", 1)[0]
    token = token.strip("[]()")
    return token[:40] if token else None



def _segment_keywords(segment: str | None) -> Sequence[str]:
    if not segment or segment == "all":
        return ()
    segment = segment.lower()
    if segment == "food":
        return FOOD_KEYWORDS
    if segment == "electronics":
        return ELECTRONICS_KEYWORDS
    return ()


def _tokenize_name(name: str) -> list[str]:
    cleaned = name.replace("/", " ").replace("-", " ").replace("(", " ").replace(")", " ")
    tokens = [tok.strip() for tok in cleaned.split() if tok.strip()]
    filtered = []
    stop = {"x", "ml", "g", "kg", "l", "入", "公克", "毫升"}
    for token in tokens:
        if token.lower() in stop:
            continue
        filtered.append(token)
    return filtered


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        if "T" in text:
            text = text.split("T", 1)[0]
        return date.fromisoformat(text)
    except ValueError:
        return None


def _linear_regression(x_vals: list[float], y_vals: list[float]) -> tuple[float, float]:
    if not x_vals or not y_vals or len(x_vals) != len(y_vals):
        return 0.0, y_vals[-1] if y_vals else 0.0
    n = len(x_vals)
    mean_x = sum(x_vals) / n
    mean_y = sum(y_vals) / n
    denom = sum((x - mean_x) ** 2 for x in x_vals)
    if denom == 0:
        return 0.0, mean_y
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(x_vals, y_vals)) / denom
    intercept = mean_y - slope * mean_x
    return slope, intercept


def _coefficient_of_variation(values: list[float]) -> float:
    if not values:
        return 1.0
    mean = sum(values) / len(values)
    if mean == 0:
        return 1.0
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    std = math.sqrt(variance)
    return std / abs(mean)


def _forecast_with_model(
    prices: list[float],
    days_ahead: int,
    model: str,
    min_train_points: int = 3,
) -> float:
    if not prices:
        return 0.0
    horizon = max(1, days_ahead)
    train = prices
    selected = model
    if model == "auto":
        selected = _select_forecast_model(prices, horizon, min_train_points=min_train_points)

    if selected == "naive":
        return max(0.0, float(train[-1]))
    if selected == "wma":
        base = _weighted_moving_average(train, window=5)
        return max(0.0, base)
    if selected == "median3":
        base = _median_recent(train, window=3)
        return max(0.0, base)

    # Linear trend as fallback model.
    x_vals = list(range(len(train)))
    slope, intercept = _linear_regression(x_vals, train)
    return max(0.0, intercept + slope * (len(train) - 1 + horizon))


def _rolling_backtest_mape(
    prices: list[float],
    days_ahead: int,
    model: str,
    min_train_points: int = 3,
) -> tuple[float | None, int]:
    horizon = max(1, days_ahead)
    start_idx = max(2, min_train_points)
    if len(prices) < start_idx + horizon:
        return None, 0

    errors: list[float] = []
    for idx in range(start_idx, len(prices) - horizon + 1):
        train = prices[:idx]
        actual = prices[idx + horizon - 1]
        if actual <= 0:
            continue
        predicted = _forecast_with_model(
            train,
            days_ahead=horizon,
            model=model,
            min_train_points=min_train_points,
        )
        errors.append(abs(actual - predicted) / actual)
    if not errors:
        return None, 0
    return (sum(errors) / len(errors) * 100.0), len(errors)


def _select_forecast_model(
    prices: list[float],
    days_ahead: int,
    min_train_points: int = 3,
) -> str:
    candidates = ("wma", "median3", "naive", "linear")
    best_model = "linear"
    best_mape = float("inf")
    for model in candidates:
        mape, samples = _rolling_backtest_mape(
            prices,
            days_ahead=max(1, days_ahead),
            model=model,
            min_train_points=max(2, min_train_points),
        )
        if mape is None or samples == 0:
            continue
        if mape < best_mape:
            best_mape = mape
            best_model = model
    if best_mape == float("inf"):
        if len(prices) <= 2:
            return "naive"
        return "wma"
    return best_model


def _weighted_moving_average(values: list[float], window: int = 5) -> float:
    if not values:
        return 0.0
    size = min(len(values), max(1, window))
    sample = values[-size:]
    weights = list(range(1, size + 1))
    denom = sum(weights)
    if denom <= 0:
        return float(sample[-1])
    return sum(v * w for v, w in zip(sample, weights)) / denom


def _median_recent(values: list[float], window: int = 3) -> float:
    if not values:
        return 0.0
    size = min(len(values), max(1, window))
    sample = sorted(values[-size:])
    mid = len(sample) // 2
    if len(sample) % 2 == 1:
        return float(sample[mid])
    return float((sample[mid - 1] + sample[mid]) / 2.0)


def _parse_pack_quantity(name: str) -> dict | None:
    text = (name or "").strip()
    if not text:
        return None
    normalized = text.replace("×", "x").replace("X", "x").replace("*", "x").replace("＊", "x")

    multipack = re.search(
        r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>公斤|kg|公克|g|毫升|ml|公升|l)\s*x\s*(?P<count>\d+)",
        normalized,
        flags=re.IGNORECASE,
    )
    if multipack:
        num = float(multipack.group("num"))
        unit = multipack.group("unit").lower()
        count = int(multipack.group("count"))
        return _unit_payload(num, unit, count, multipack.group(0))

    single = re.search(
        r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>公斤|kg|公克|g|毫升|ml|公升|l)",
        normalized,
        flags=re.IGNORECASE,
    )
    if single:
        num = float(single.group("num"))
        unit = single.group("unit").lower()
        return _unit_payload(num, unit, 1, single.group(0))

    count_only = re.search(r"(?P<count>\d+)\s*入", normalized)
    if count_only:
        count = int(count_only.group("count"))
        if count > 0:
            return {
                "unit_type": "count",
                "quantity": float(count),
                "quantity_text": count_only.group(0),
            }
    return None


def _unit_payload(num: float, unit: str, count: int, text: str) -> dict | None:
    total = num * max(1, count)
    if unit in {"公斤", "kg"}:
        return {"unit_type": "mass_g", "quantity": total * 1000.0, "quantity_text": text}
    if unit in {"公克", "g"}:
        return {"unit_type": "mass_g", "quantity": total, "quantity_text": text}
    if unit in {"毫升", "ml"}:
        return {"unit_type": "volume_ml", "quantity": total, "quantity_text": text}
    if unit in {"公升", "l"}:
        return {"unit_type": "volume_ml", "quantity": total * 1000.0, "quantity_text": text}
    return None
