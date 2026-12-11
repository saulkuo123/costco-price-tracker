from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import pricedb
from .backfill import backfill_from_raw, backfill_missing_dates
from .catalog import (
    DEFAULT_MAX_REQUESTS,
    MIN_DELAY_SECONDS,
    CatalogCrawler,
    format_zh_summary,
)
from .category_config import CrawlTarget, load_targets, write_example_config
from .config import NotificationSettings, load_env
from .crawler import CostcoCrawler
from .dashboard import generate_dashboard_html
from .dashboard_v2 import generate_dashboard_v2_html
from .notifier import Notifier
from .raw_audit import audit_raw_payload_dir
from .reporting import build_daily_report, write_report_json, write_report_markdown
from .scheduler import run_daily
from .schema_guard import run_schema_drift_guard
from .service import TrackerService
from .site import build_site
from .storage import SQLiteStore
from .weekly_brief import generate_weekly_brief

ORDER_BY_CHOICES = ["name", "sku", "brand", "category", "price", "fetched_at", "availability"]
SORT_CHOICES = ["relevance", "price-asc", "price-desc", "name-asc", "name-desc", "newest"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="costco-tracker",
        description="Costco Taiwan tracker (crawl/export/alerts/analytics/dashboard)",
    )
    parser.add_argument("--db", help="SQLite database path")
    parser.add_argument("--env", default=".env", help="Environment file for notification settings")

    sub = parser.add_subparsers(dest="command", required=True)

    crawl = sub.add_parser("crawl", help="Crawl a Costco category/listing URL")
    crawl.add_argument("--category-url", required=True)
    crawl.add_argument("--category-name")
    crawl.add_argument("--max-pages", type=int, default=1)
    crawl.add_argument("--delay", type=float, default=1.0)
    crawl.add_argument("--sort", default="relevance", choices=SORT_CHOICES)
    crawl.add_argument("--save-raw-dir")

    crawl_config = sub.add_parser("crawl-config", help="Batch crawl from JSON config targets")
    crawl_config.add_argument("--config", required=True)
    crawl_config.add_argument("--max-pages", type=int)
    crawl_config.add_argument("--delay", type=float)
    crawl_config.add_argument("--sort", choices=SORT_CHOICES)
    crawl_config.add_argument("--tag", action="append")
    crawl_config.add_argument("--save-raw-dir")

    crawl_all = sub.add_parser(
        "crawl-all",
        help="Crawl full Costco Taiwan catalog into a compressed JSONL snapshot",
    )
    crawl_all.add_argument("--out", default="data/snapshots", help="Output directory for snapshots")
    crawl_all.add_argument(
        "--delay",
        type=float,
        default=MIN_DELAY_SECONDS,
        help="Minimum seconds between request starts (must be >= 1.5)",
    )
    crawl_all.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_MAX_REQUESTS,
        help="Hard cap on total HTTP requests including retries",
    )
    crawl_all.add_argument("--max-pages", type=int, help="Optional maximum number of pages to fetch")
    crawl_all.add_argument("--sort", default="relevance", choices=SORT_CHOICES)

    db_ingest = sub.add_parser("db-ingest", help="匯入目錄中的新快照")
    db_rebuild = sub.add_parser("db-rebuild", help="從快照重建價格資料庫")
    db_events = sub.add_parser("db-events", help="列出價格與庫存等事件")
    for command in (db_ingest, db_rebuild, db_events):
        command.add_argument("--db", dest="price_db", help="價格資料庫路徑（預設 data/prices.db）")
    for command in (db_ingest, db_rebuild):
        command.add_argument("--snapshots", default=pricedb.DEFAULT_SNAPSHOTS, help="快照目錄")
    db_ingest.add_argument("--accept-mass-absence", metavar="RUN_ID", help="確認指定批次的大量下架或較小缺席基準")
    db_rebuild.add_argument("--allow-skipped", action="store_true", help="略過無效的快照後仍發布")
    db_rebuild.add_argument(
        "--restore-approvals-from-db", action="store_true", help="從原資料庫還原缺少的下架核准紀錄",
    )
    db_rebuild.add_argument(
        "--force", action="store_true",
        help="允許移除來源缺少的已入庫批次，或取代無本專案識別碼的毀損 SQLite",
    )
    db_events.add_argument("--days", type=int, default=7, help="查詢天數（含基準日）")
    db_events.add_argument("--type", choices=pricedb.EVENT_TYPES, help="事件類型")
    db_events.add_argument("--date", type=date.fromisoformat, help="基準日 YYYY-MM-DD（預設台北今天）")

    site = sub.add_parser("build-site", help="建立好市多買物筆記靜態網站")
    site.add_argument("--db", dest="price_db", help="價格資料庫路徑（預設 data/prices.db）")
    site.add_argument("--out", default="site/", help="網站輸出目錄")
    site.add_argument("--date", help="台北基準日 YYYY-MM-DD（預設最近抓取日）")
    site.add_argument("--images", default="remote", help="圖片模式 remote 或 none")

    discover = sub.add_parser("discover", help="Discover Costco Taiwan category codes")
    discover.add_argument("--limit", type=int, default=80)
    discover.add_argument("--focus", action="store_true", help="Food/electronics focus")
    discover.add_argument("--keyword")
    discover.add_argument("--json")

    init_config = sub.add_parser("init-config", help="Generate starter JSON config")
    init_config.add_argument("--path", default="config/targets.json")
    init_config.add_argument("--preset", default="starter", choices=["starter", "food-electronics"])
    init_config.add_argument("--limit", type=int, default=12)

    expand = sub.add_parser("expand-categories", help="Auto append new categories into config")
    expand.add_argument("--config", required=True)
    expand.add_argument("--limit", type=int, default=8)
    expand.add_argument("--tag", choices=["food", "electronics"])

    latest = sub.add_parser("latest", help="Get latest price by SKU or URL")
    latest.add_argument("--sku")
    latest.add_argument("--url")

    export = sub.add_parser("export", help="Export latest product data to CSV")
    export.add_argument("--csv", default="exports/latest_prices.csv")
    export.add_argument("--order-by", default="name", choices=ORDER_BY_CHOICES)
    export.add_argument("--desc", action="store_true")

    export_json = sub.add_parser("export-json", help="Export latest product data to JSON")
    export_json.add_argument("--json", default="exports/latest_prices.json")
    export_json.add_argument("--order-by", default="name", choices=ORDER_BY_CHOICES)
    export_json.add_argument("--desc", action="store_true")

    compare = sub.add_parser("compare", help="Compare yesterday and today prices")
    compare.add_argument("--date", help="YYYY-MM-DD")
    compare.add_argument("--notify", action="store_true")
    compare.add_argument("--min-drop-pct", type=float, default=0.0)
    compare.add_argument("--min-drop-amount", type=float, default=0.0)
    compare.add_argument("--report-json")
    compare.add_argument("--report-md")
    compare.add_argument("--top", type=int, default=50)

    report = sub.add_parser("report", help="Generate daily report files")
    report.add_argument("--date", help="YYYY-MM-DD")
    report.add_argument("--json", default="reports/daily_report.json")
    report.add_argument("--md", default="reports/daily_report.md")
    report.add_argument("--top", type=int, default=50)

    drops = sub.add_parser("drops", help="Top price-drop ranking")
    drops.add_argument("--date", help="YYYY-MM-DD")
    drops.add_argument("--limit", type=int, default=20)
    drops.add_argument("--min-drop-pct", type=float, default=0.0)
    drops.add_argument("--min-drop-amount", type=float, default=0.0)

    historical_low = sub.add_parser("historical-low", help="Historical low detection and break-low alerts")
    historical_low.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    historical_low.add_argument("--limit", type=int, default=30)
    historical_low.add_argument("--only-new", action="store_true")
    historical_low.add_argument("--notify", action="store_true")
    historical_low.add_argument("--json")

    new_tracker = sub.add_parser("new-tracker", help="Track products first seen in recent N days")
    new_tracker.add_argument("--days", type=int, default=30)
    new_tracker.add_argument("--limit", type=int, default=100)

    stock_events = sub.add_parser("stock-events", help="Out-of-stock/restock timeline")
    stock_events.add_argument("--days", type=int, default=7)
    stock_events.add_argument("--type", choices=["out_of_stock", "restock"])
    stock_events.add_argument("--limit", type=int, default=100)

    price_index = sub.add_parser("price-index", help="Daily price index for food/electronics")
    price_index.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    price_index.add_argument("--days", type=int, default=30)
    price_index.add_argument("--json")

    electronics = sub.add_parser("electronics-monitor", help="Electronics volatility monitor")
    electronics.add_argument("--days", type=int, default=30)
    electronics.add_argument("--limit", type=int, default=30)

    brands = sub.add_parser("brand-dashboard", help="Brand-level dashboard metrics")
    brands.add_argument("--limit", type=int, default=20)

    quality = sub.add_parser("quality-check", help="Data quality diagnostics")
    quality.add_argument("--stale-days", type=int, default=14)

    unit_price = sub.add_parser("unit-price", help="Estimate unit price (per 100g/L/item)")
    unit_price.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    unit_price.add_argument("--limit", type=int, default=50)
    unit_price.add_argument("--json")

    promo = sub.add_parser("promo-window", help="Promotion window extraction and countdown")
    promo.add_argument("--days", type=int, default=14)
    promo.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    promo.add_argument("--include-ended", action="store_true")
    promo.add_argument("--limit", type=int, default=100)
    promo.add_argument("--notify", action="store_true")
    promo.add_argument("--json")

    forecast = sub.add_parser("price-forecast", help="Simple price trend forecast")
    forecast.add_argument("--days-ahead", type=int, default=7)
    forecast.add_argument("--lookback-days", type=int, default=45)
    forecast.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    forecast.add_argument("--limit", type=int, default=30)
    forecast.add_argument("--json")

    forecast_backtest = sub.add_parser("forecast-backtest", help="Backtest forecast model and report MAPE")
    forecast_backtest.add_argument("--days-ahead", type=int, default=1)
    forecast_backtest.add_argument("--lookback-days", type=int, default=60)
    forecast_backtest.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    forecast_backtest.add_argument("--min-train-points", type=int, default=3)
    forecast_backtest.add_argument("--use-daily", action="store_true")
    forecast_backtest.add_argument("--max-skus", type=int)
    forecast_backtest.add_argument("--json")

    seasonality = sub.add_parser("category-seasonality", help="Category seasonality heat analysis")
    seasonality.add_argument("--years", type=int, default=2)
    seasonality.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    seasonality.add_argument("--limit", type=int, default=20)
    seasonality.add_argument("--json")

    keyword_perf = sub.add_parser("keyword-performance", help="Keyword hit/performance ranking")
    keyword_perf.add_argument("--days", type=int, default=30)
    keyword_perf.add_argument("--limit", type=int, default=20)
    keyword_perf.add_argument("--json")

    category_insights = sub.add_parser("category-insights", help="Category-level analytics summary")
    category_insights.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    category_insights.add_argument("--limit", type=int, default=20)

    alert_preview = sub.add_parser("alert-preview", help="Preview alerts without sending notification")
    alert_preview.add_argument("--date", help="YYYY-MM-DD")
    alert_preview.add_argument("--min-drop-pct", type=float, default=0.0)
    alert_preview.add_argument("--min-drop-amount", type=float, default=0.0)
    alert_preview.add_argument("--json")

    raw_audit = sub.add_parser("raw-audit", help="Audit saved raw payload directory")
    raw_audit.add_argument("--path", required=True)

    weekly = sub.add_parser("weekly-brief", help="Generate weekly markdown brief")
    weekly.add_argument("--output", default="reports/weekly_brief.md")
    weekly.add_argument("--days", type=int, default=7)

    suggest = sub.add_parser("suggest-watchlist", help="Suggest keyword watchlist from product names")
    suggest.add_argument("--segment", choices=["all", "food", "electronics"], default="all")
    suggest.add_argument("--limit", type=int, default=20)

    drift = sub.add_parser("schema-drift-guard", help="Detect API schema drift from raw payloads")
    drift.add_argument("--path", required=True)
    drift.add_argument("--baseline", default="config/schema_baseline.json")
    drift.add_argument("--update-baseline", action="store_true")
    drift.add_argument("--json")

    backfill = sub.add_parser("backfill", help="Backfill missing dates from stored raw payloads")
    backfill.add_argument("--path", required=True)
    backfill.add_argument("--start", help="YYYY-MM-DD")
    backfill.add_argument("--end", help="YYYY-MM-DD")
    backfill.add_argument("--auto-days", type=int)
    backfill.add_argument("--json")

    dashboard = sub.add_parser("dashboard", help="Generate local HTML dashboard")
    dashboard.add_argument("--output", default="dashboard/index.html")
    dashboard.add_argument("--days", type=int, default=30)

    dashboard_v2 = sub.add_parser("dashboard-v2", help="Generate interactive dashboard V2")
    dashboard_v2.add_argument("--output", default="dashboard/index_v2.html")
    dashboard_v2.add_argument("--days", type=int, default=30)
    dashboard_v2.add_argument("--max-rows", type=int, default=1200)

    cooldown = sub.add_parser("alert-cooldown", help="Inspect/cleanup notification cooldown records")
    cooldown_sub = cooldown.add_subparsers(dest="subcmd", required=True)
    cooldown_list = cooldown_sub.add_parser("list")
    cooldown_list.add_argument("--limit", type=int, default=50)
    cooldown_clean = cooldown_sub.add_parser("cleanup")
    cooldown_clean.add_argument("--days", type=int, default=30)
    cooldown_stats = cooldown_sub.add_parser("stats")
    cooldown_stats.add_argument("--hours", type=int, default=24)

    subscribe = sub.add_parser("subscribe", help="Keyword subscription management")
    subscribe_sub = subscribe.add_subparsers(dest="subcmd", required=True)
    sub_add = subscribe_sub.add_parser("add")
    sub_add.add_argument("--keyword", required=True)
    sub_add.add_argument("--min-drop-pct", type=float, default=0.0)
    sub_add.add_argument("--min-drop-amount", type=float, default=0.0)
    subscribe_sub.add_parser("list")
    sub_rm = subscribe_sub.add_parser("remove")
    sub_rm.add_argument("--target", required=True, help="keyword or id")
    sub_enable = subscribe_sub.add_parser("enable")
    sub_enable.add_argument("--target", required=True)
    sub_disable = subscribe_sub.add_parser("disable")
    sub_disable.add_argument("--target", required=True)

    daemon = sub.add_parser("schedule", help="Daily crawl + compare + summary + report")
    daemon.add_argument("--config")
    daemon.add_argument("--category-url", action="append")
    daemon.add_argument("--category-name", action="append")
    daemon.add_argument("--max-pages", type=int)
    daemon.add_argument("--delay", type=float)
    daemon.add_argument("--sort", choices=SORT_CHOICES)
    daemon.add_argument("--time", default="08:00")
    daemon.add_argument("--save-raw-dir")
    daemon.add_argument("--report-dir", default="reports")
    daemon.add_argument("--min-drop-pct", type=float, default=0.0)
    daemon.add_argument("--min-drop-amount", type=float, default=0.0)
    daemon.add_argument("--run-once", action="store_true", help="Run one cycle immediately and exit")
    daemon.add_argument(
        "--until-next-run",
        action="store_true",
        help="Wait until --time, run one cycle, then exit",
    )

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "build-site":
        if _cmd_build_site(args):
            sys.exit(1)
        return
    if args.command == "crawl-all":
        exit_code = _cmd_crawl_all(parser, args)
        if exit_code != 0:
            sys.exit(exit_code)
        return
    if args.command in {"db-ingest", "db-rebuild", "db-events"}:
        exit_code = _cmd_price_db(parser, args)
        if exit_code != 0:
            sys.exit(exit_code)
        return

    if args.db is None:
        args.db = "data/costco.db"

    load_env(args.env)

    crawler = CostcoCrawler()
    lightweight_cmds = {"discover", "init-config"}
    if args.command in lightweight_cmds:
        if args.command == "discover":
            _cmd_discover(crawler, args)
        else:
            _cmd_init_config(crawler, args)
        return

    store = SQLiteStore(args.db)
    settings = NotificationSettings.from_env()
    notifier = Notifier(settings)
    service = TrackerService(store=store, crawler=crawler, notifier=notifier)

    try:
        cmd = args.command
        if cmd == "crawl":
            _cmd_crawl(service, args)
        elif cmd == "crawl-config":
            _cmd_crawl_config(service, args)
        elif cmd == "expand-categories":
            _cmd_expand_categories(crawler, store, args)
        elif cmd == "latest":
            _cmd_latest(store, parser, args)
        elif cmd == "export":
            _cmd_export(store, args)
        elif cmd == "export-json":
            _cmd_export_json(store, args)
        elif cmd == "compare":
            _cmd_compare(store, service, args)
        elif cmd == "report":
            _cmd_report(store, args)
        elif cmd == "drops":
            _cmd_drops(store, args)
        elif cmd == "historical-low":
            _cmd_historical_low(store, notifier, args)
        elif cmd == "new-tracker":
            _cmd_new_tracker(store, args)
        elif cmd == "stock-events":
            _cmd_stock_events(store, args)
        elif cmd == "price-index":
            _cmd_price_index(store, args)
        elif cmd == "electronics-monitor":
            _cmd_electronics_monitor(store, args)
        elif cmd == "brand-dashboard":
            _cmd_brand_dashboard(store, args)
        elif cmd == "quality-check":
            _cmd_quality_check(store, args)
        elif cmd == "unit-price":
            _cmd_unit_price(store, args)
        elif cmd == "promo-window":
            _cmd_promo_window(store, notifier, args)
        elif cmd == "price-forecast":
            _cmd_price_forecast(store, args)
        elif cmd == "forecast-backtest":
            _cmd_forecast_backtest(store, args)
        elif cmd == "category-seasonality":
            _cmd_category_seasonality(store, args)
        elif cmd == "keyword-performance":
            _cmd_keyword_performance(store, args)
        elif cmd == "category-insights":
            _cmd_category_insights(store, args)
        elif cmd == "alert-preview":
            _cmd_alert_preview(service, args)
        elif cmd == "alert-cooldown":
            _cmd_alert_cooldown(store, args)
        elif cmd == "raw-audit":
            _cmd_raw_audit(args)
        elif cmd == "schema-drift-guard":
            _cmd_schema_drift_guard(args)
        elif cmd == "backfill":
            _cmd_backfill(store, crawler, parser, args)
        elif cmd == "weekly-brief":
            _cmd_weekly_brief(store, args)
        elif cmd == "suggest-watchlist":
            _cmd_suggest_watchlist(store, args)
        elif cmd == "dashboard":
            _cmd_dashboard(store, args)
        elif cmd == "dashboard-v2":
            _cmd_dashboard_v2(store, args)
        elif cmd == "subscribe":
            _cmd_subscribe(store, args)
        elif cmd == "schedule":
            _cmd_schedule(service, store, parser, args)
    finally:
        store.close()


def _cmd_crawl_all(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    crawler: CatalogCrawler | None = None,
) -> int:
    if not math.isfinite(args.delay) or args.delay < MIN_DELAY_SECONDS:
        parser.error(f"--delay must be at least {MIN_DELAY_SECONDS} seconds (got {args.delay})")
    if args.max_requests < 1:
        parser.error(f"--max-requests must be a positive integer (got {args.max_requests})")
    if args.max_pages is not None and args.max_pages < 1:
        parser.error(f"--max-pages must be a positive integer (got {args.max_pages})")

    active_crawler = crawler or CatalogCrawler()
    result = active_crawler.crawl(
        out_dir=args.out,
        delay_seconds=args.delay,
        max_requests=args.max_requests,
        max_pages=args.max_pages,
        sort=args.sort,
    )
    print(format_zh_summary(result))
    return 0 if result.complete else 3


_PRICE_EVENT_LABELS = {
    "price_drop": "降價",
    "price_rise": "漲價",
    "out_of_stock": "缺貨",
    "restocked": "補貨",
    "new_arrival": "新上架",
    "disappeared": "下架",
    "reappeared": "重新上架",
}


def _print_price_ingest_result(
    prefix: str, result: pricedb.IngestResult, *, fail_on_deferred: bool = False,
) -> int:
    for message in (*result.skipped, *result.refused, *result.warnings, *result.absence_warnings.values()):
        print(message, file=sys.stderr)
    accepted = ""
    if result.accepted_absence is not None:
        accepted = f"已確認 {result.accepted_absence} 件商品下架（批次 {result.accepted_run_id}）。"
    if result.accepted_baseline is not None:
        if result.accepted_date is not None:
            accepted = f"將發布 {result.accepted_absence} 件商品下架，事件日期為 {result.accepted_date}。"
        accepted = f"已採用 {result.accepted_baseline} 為新的缺席基準。{accepted}"
    restored = ""
    if result.restored_approvals:
        restored = f"已從資料庫還原 {result.restored_approvals} 筆核准紀錄。"
        if result.restored_approval_times:
            restored += f"其中 {result.restored_approval_times} 筆未儲存原核准時間，使用還原時間（UTC）。"
    print(
        f"{prefix}已入庫 {result.unchanged} 批，略過 {len(result.skipped)} 批，"
        f"拒絕 {len(result.refused)} 批，缺席延後 {result.deferred_absence} 批，"
        f"{result.invalid_products} 件商品、"
        f"{result.invalid_fields} 個欄位改存 NULL。{accepted}{restored}"
    )
    if result.skipped or result.refused:
        return 2
    return 3 if fail_on_deferred and result.deferred_absence else 0


def _cmd_price_db(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    db_path = args.price_db or args.db or pricedb.DEFAULT_DB
    try:
        if args.command == "db-events":
            if args.days < 1:
                parser.error("--days 必須大於 0")
            reference = args.date or datetime.now(pricedb.TAIPEI).date()
            with pricedb.PriceDB(db_path) as db:
                events = db.recent_events(reference, args.days, args.type)
            print(f"截至 {reference} 共 {len(events)} 筆事件")
            for event in events:
                label = _PRICE_EVENT_LABELS[event["type"]]
                values = ""
                if event["old_value"] is not None:
                    values = f"（{event['old_value']} → {event['new_value']}）"
                name = event["name"] or ""
                print(f"{event['crawl_date']} {label} {event['code']} {name}{values}".rstrip())
            return 0

        if args.command == "db-rebuild":
            result = pricedb.rebuild_database(
                args.snapshots, db_path, allow_skipped=args.allow_skipped, force=args.force,
                restore_approvals_from_db=args.restore_approvals_from_db,
            )
            return _print_price_ingest_result(f"重建完成，匯入 {result.ingested} 批。", result)
        result = pricedb.ingest_directory(
            args.snapshots, db_path, accept_mass_absence=args.accept_mass_absence,
        )
        return _print_price_ingest_result(
            f"匯入 {result.ingested} 批，", result, fail_on_deferred=True,
        )
    except pricedb.RebuildBlocked as exc:
        prefix = "重建未發布。" if args.command == "db-rebuild" else "匯入未完成。"
        return _print_price_ingest_result(prefix, exc.result)
    except (OSError, sqlite3.Error, ValueError, OverflowError) as exc:
        print(f"價格資料庫處理失敗：{exc}", file=sys.stderr)
        return 1


def _cmd_build_site(args: argparse.Namespace) -> int:
    try:
        reference = None
        if args.date is not None:
            try:
                reference = date.fromisoformat(args.date)
                if reference.isoformat() != args.date:
                    raise ValueError
            except ValueError:
                raise ValueError("基準日請使用有效的 YYYY-MM-DD 日期。") from None
        result = build_site(
            args.price_db or args.db or pricedb.DEFAULT_DB, args.out,
            reference=reference, images=args.images,
        )
    except (OSError, sqlite3.Error, ValueError, OverflowError) as exc:
        print(f"網站建立失敗：{exc}", file=sys.stderr)
        return 1
    if result.skipped_codes:
        samples = "、".join(ascii(code) for code in result.skipped_codes[:5])
        print(f"略過 {len(result.skipped_codes)} 個無效或重複品號：{samples}", file=sys.stderr)
    print(f"網站建立完成，共 {result.products:,} 項商品。基準日 {result.reference}。")
    return 0


def _cmd_crawl(service: TrackerService, args: argparse.Namespace) -> None:
    summary = service.crawl_category(
        category_url=args.category_url,
        category_name=args.category_name,
        max_pages=args.max_pages,
        delay_seconds=args.delay,
        sort_key=args.sort,
        raw_output_dir=_raw_run_dir(args.save_raw_dir),
    )
    print(
        f"Fetched={summary.fetched}, new={summary.inserted_products}, updated={summary.updated_products}, "
        f"price_rows={summary.inserted_prices}, raw={summary.raw_payload_files}, "
        f"out_of_stock={summary.out_of_stock}, restocked={summary.restocked}"
    )


def _cmd_crawl_config(service: TrackerService, args: argparse.Namespace) -> None:
    targets = load_targets(args.config)
    if args.tag:
        tags = {tag.strip().lower() for tag in args.tag if tag.strip()}
        targets = [target for target in targets if {t.lower() for t in target.tags} & tags]

    if not targets:
        print("No targets to run")
        return

    raw_dir = _raw_run_dir(args.save_raw_dir)
    totals = {
        "fetched": 0,
        "new": 0,
        "updated": 0,
        "price_rows": 0,
        "raw": 0,
        "out": 0,
        "restocked": 0,
    }

    for target in targets:
        max_pages = args.max_pages if args.max_pages is not None else target.max_pages
        delay = args.delay if args.delay is not None else target.delay_seconds
        sort_key = args.sort or target.sort_key

        summary = service.crawl_category(
            category_url=target.category_url,
            category_name=target.category_name,
            max_pages=max_pages,
            delay_seconds=delay,
            sort_key=sort_key,
            raw_output_dir=raw_dir,
        )
        totals["fetched"] += summary.fetched
        totals["new"] += summary.inserted_products
        totals["updated"] += summary.updated_products
        totals["price_rows"] += summary.inserted_prices
        totals["raw"] += summary.raw_payload_files
        totals["out"] += summary.out_of_stock
        totals["restocked"] += summary.restocked
        print(
            f"- {target.category_name or target.category_url}: fetched={summary.fetched}, "
            f"new={summary.inserted_products}, updated={summary.updated_products}, "
            f"out={summary.out_of_stock}, restocked={summary.restocked}"
        )

    print(
        "Batch done: "
        f"fetched={totals['fetched']}, new={totals['new']}, updated={totals['updated']}, "
        f"price_rows={totals['price_rows']}, raw={totals['raw']}, "
        f"out={totals['out']}, restocked={totals['restocked']}"
    )


def _cmd_discover(crawler: CostcoCrawler, args: argparse.Namespace) -> None:
    rows = crawler.recommend_tw_focus_categories(limit=args.limit) if args.focus else crawler.discover_tw_categories(
        limit=args.limit
    )

    if args.keyword:
        keyword = args.keyword.strip().lower()
        rows = [row for row in rows if keyword in str(row.get("name", "")).lower()]

    for row in rows:
        code = row.get("code") or ""
        name = row.get("name") or ""
        count = row.get("count") or 0
        tags = ",".join(row.get("tags", []))
        tag_text = f" [{tags}]" if tags else ""
        print(f"{code:>10} | {count:>5} | {name}{tag_text}")

    if args.json:
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved: {target}")


def _cmd_init_config(crawler: CostcoCrawler, args: argparse.Namespace) -> None:
    target_path = Path(args.path)
    if args.preset == "starter":
        output = write_example_config(target_path)
        print(f"Created config: {output}")
        return

    rec = crawler.recommend_tw_focus_categories(limit=max(args.limit * 3, 40))
    food = [row for row in rec if "food" in row.get("tags", [])][: args.limit // 2 + args.limit % 2]
    elec = [row for row in rec if "electronics" in row.get("tags", [])][: args.limit // 2]
    merged = (food + elec)[: args.limit]

    payload = {"targets": []}
    for row in merged:
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        query = quote(f":relevance:category:{code}", safe="")
        payload["targets"].append(
            {
                "category_url": f"https://www.costco.com.tw/search?q={query}",
                "category_name": row.get("name"),
                "max_pages": 2,
                "delay_seconds": 1.0,
                "sort_key": "relevance",
                "enabled": True,
                "tags": row.get("tags", []),
            }
        )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Created config: {target_path} (targets={len(payload['targets'])})")


def _cmd_expand_categories(crawler: CostcoCrawler, store: SQLiteStore, args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    if config_path.exists():
        config = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        config = {"targets": []}

    existing_targets = config.get("targets", [])
    existing_codes = set()
    for target in existing_targets:
        code = _extract_category_code_from_target_url(target.get("category_url", ""))
        if code:
            existing_codes.add(code)

    rec = crawler.recommend_tw_focus_categories(limit=200)
    if args.tag:
        rec = [row for row in rec if args.tag in row.get("tags", [])]
    inserted = 0

    for row in rec:
        code = str(row.get("code") or "").strip()
        if not code or code in existing_codes:
            continue
        query = quote(f":relevance:category:{code}", safe="")
        existing_targets.append(
            {
                "category_url": f"https://www.costco.com.tw/search?q={query}",
                "category_name": row.get("name"),
                "max_pages": 2,
                "delay_seconds": 1.0,
                "sort_key": "relevance",
                "enabled": True,
                "tags": row.get("tags", []),
            }
        )
        existing_codes.add(code)
        inserted += 1
        if inserted >= args.limit:
            break

    config["targets"] = existing_targets
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    catalog_rows = crawler.recommend_tw_focus_categories(limit=200)
    store.upsert_category_catalog(catalog_rows)
    print(f"Expanded config: {config_path}, added={inserted}, total={len(existing_targets)}")


def _cmd_latest(store: SQLiteStore, parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    key = args.sku or args.url
    if not key:
        parser.error("latest requires --sku or --url")
    row = store.get_latest_price(key)
    if not row:
        print(f"No data found for: {key}")
        total = store.count_latest_products()
        print(f"Current indexed products: {total}")
        for sample in store.get_recent_samples(limit=5):
            print(f"- sample sku={sample['sku']} | {sample['name']}")
        return
    currency = row["currency"] or ""
    price = "N/A" if row["price"] is None else f"{currency} {row['price']:.2f}".strip()
    print(f"SKU: {row['sku']}")
    print(f"Name: {row['name']}")
    print(f"Brand: {row['brand'] or ''}")
    print(f"Category: {row['category'] or ''}")
    print(f"Price: {price}")
    print(f"URL: {row['product_url']}")
    print(f"Fetched at: {row['crawled_at']}")


def _cmd_export(store: SQLiteStore, args: argparse.Namespace) -> None:
    path = store.export_latest_prices_csv(args.csv, args.order_by, args.desc)
    row_count = store.count_latest_products()
    print(f"Exported CSV: {path} (rows={row_count})")
    if row_count == 0:
        print("WARN: no product rows were exported. Run crawl/crawl-config first.")


def _cmd_export_json(store: SQLiteStore, args: argparse.Namespace) -> None:
    path = store.export_latest_prices_json(args.json, args.order_by, args.desc)
    row_count = store.count_latest_products()
    print(f"Exported JSON: {path} (rows={row_count})")
    if row_count == 0:
        print("WARN: no product rows were exported. Run crawl/crawl-config first.")


def _cmd_compare(store: SQLiteStore, service: TrackerService, args: argparse.Namespace) -> None:
    run_date = date.fromisoformat(args.date) if args.date else None
    if args.notify:
        changed_count, new_count, channels = service.compare_and_notify(
            run_date=run_date,
            min_drop_pct=args.min_drop_pct,
            min_drop_amount=args.min_drop_amount,
        )
        print(f"notified={','.join(channels) if channels else 'none'}")
        print(f"drop_events={changed_count}, new_products={new_count}")

    changes, new_products = store.compare_yesterday_today(run_date=run_date)
    if args.report_json or args.report_md:
        report_date = run_date or date.today()
        report = build_daily_report(report_date, changes, new_products, top_n=args.top)
        if args.report_json:
            print(f"Report JSON: {write_report_json(report, args.report_json)}")
        if args.report_md:
            print(f"Report Markdown: {write_report_markdown(report, args.report_md)}")

    print(f"price_changes={len(changes)}, new_products={len(new_products)}")


def _cmd_report(store: SQLiteStore, args: argparse.Namespace) -> None:
    run_date = date.fromisoformat(args.date) if args.date else date.today()
    changes, new_products = store.compare_yesterday_today(run_date=run_date)
    report = build_daily_report(run_date, changes, new_products, top_n=args.top)
    print(f"Report JSON: {write_report_json(report, args.json)}")
    print(f"Report Markdown: {write_report_markdown(report, args.md)}")


def _cmd_drops(store: SQLiteStore, args: argparse.Namespace) -> None:
    run_date = date.fromisoformat(args.date) if args.date else None
    rows = store.get_price_drop_rank(
        run_date=run_date,
        limit=args.limit,
        min_drop_pct=args.min_drop_pct,
        min_drop_amount=args.min_drop_amount,
    )
    for row in rows:
        print(
            f"- {row['name']} ({row['sku']}): {row['old_price']:.2f} -> {row['new_price']:.2f} "
            f"(-{row['drop_pct']:.1f}%)"
        )


def _cmd_historical_low(store: SQLiteStore, notifier: Notifier, args: argparse.Namespace) -> None:
    rows = store.get_historical_lows(segment=args.segment, limit=args.limit, only_new_lows=args.only_new)
    for row in rows:
        tag = "NEW_LOW" if row["is_new_low"] else ("FIRST_SEEN" if row["is_first_observation"] else "KEEP")
        low_text = "N/A" if row["previous_low"] is None else f"{row['previous_low']:.2f}"
        print(
            f"- [{tag}] {row['name']} ({row['sku']}): latest={row['latest_price']:.2f}, "
            f"hist_low={row['historical_low']:.2f}, prev_low={low_text}, points={row['points']}"
        )
    if args.json:
        _write_json_output(args.json, rows)
    if args.notify and rows:
        top = [row for row in rows if row["is_new_low"]][:20]
        if top:
            lines = ["[Costco TW Tracker] Historical Low Alert"]
            for row in top:
                lines.append(
                    f"- {row['name']} ({row['sku']}): {row['latest_price']:.2f} "
                    f"(previous_low={row['previous_low'] if row['previous_low'] is not None else 'N/A'})\n"
                    f"  {row['product_url']}"
                )
            sent = _notify_with_cooldown(
                store=store,
                notifier=notifier,
                message="\n".join(lines),
                alert_key=f"historical_low:{date.today().isoformat()}",
                cooldown_minutes=max(0, notifier.settings.alert_cooldown_minutes),
            )
            print(f"notified={','.join(sent) if sent else 'none'}")


def _cmd_new_tracker(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_new_product_tracking(days=args.days, limit=args.limit)
    for row in rows[: args.limit]:
        delta_pct = row["price_delta_pct"]
        delta_text = "N/A" if delta_pct is None else f"{delta_pct:.1f}%"
        print(
            f"- {row['first_seen_at']} | {row['name']} ({row['sku']}) | "
            f"first={row['first_price']} latest={row['latest_price']} delta={delta_text}"
        )


def _cmd_stock_events(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_stock_events(days=args.days, event_type=args.type, limit=args.limit)
    for row in rows:
        print(f"- {row['crawled_at']} [{row['event_type']}] {row['name']} ({row['sku']})")


def _cmd_price_index(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_daily_price_index(segment=args.segment, days=args.days)
    for row in rows:
        print(f"- {row['date']}: avg={row['avg_price']:.2f} count={row['count']}")
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved: {path}")


def _cmd_electronics_monitor(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_electronics_monitor(days=args.days, limit=args.limit)
    for row in rows:
        print(
            f"- {row['name']} ({row['sku']}): vol={row['volatility_pct']:.1f}% "
            f"min={row['min_price']:.2f} max={row['max_price']:.2f}"
        )


def _cmd_brand_dashboard(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_brand_dashboard(limit=args.limit)
    for row in rows:
        avg = "N/A" if row["avg_price"] is None else f"{row['avg_price']:.2f}"
        print(
            f"- {row['brand']}: products={row['product_count']}, avg={avg}, "
            f"changed_7d={row['changed_skus_7d']}"
        )


def _cmd_quality_check(store: SQLiteStore, args: argparse.Namespace) -> None:
    report = store.get_quality_report(stale_days=args.stale_days)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def _cmd_unit_price(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_unit_price_report(segment=args.segment, limit=args.limit)
    for row in rows:
        print(
            f"- {row['name']} ({row['sku']}): price={row['price']:.2f}, "
            f"{row['unit_price_label']}={row['unit_price']:.2f}, qty={row['quantity_text']}"
        )
    if args.json:
        _write_json_output(args.json, rows)


def _cmd_promo_window(store: SQLiteStore, notifier: Notifier, args: argparse.Namespace) -> None:
    rows = store.get_promo_windows(
        days=args.days,
        segment=args.segment,
        include_ended=args.include_ended,
        limit=args.limit,
    )
    for row in rows:
        left = "N/A" if row["days_left"] is None else f"{row['days_left']}d"
        discount = "N/A" if row["promo_discount"] is None else f"{row['promo_discount']:.2f}"
        print(
            f"- [{row['status']}] {row['name']} ({row['sku']}): "
            f"start={row['promo_start']}, end={row['promo_end']}, left={left}, discount={discount}"
        )
    if args.json:
        _write_json_output(args.json, rows)
    if args.notify and rows:
        ending = [row for row in rows if row["status"] == "active" and row["days_left"] is not None and row["days_left"] <= args.days][:20]
        if ending:
            lines = [f"[Costco TW Tracker] Promo Ending Soon (<= {args.days} days)"]
            for row in ending:
                lines.append(
                    f"- {row['name']} ({row['sku']}) end={row['promo_end']} left={row['days_left']}d\n"
                    f"  {row['product_url']}"
                )
            sent = _notify_with_cooldown(
                store=store,
                notifier=notifier,
                message="\n".join(lines),
                alert_key=f"promo_window:{date.today().isoformat()}",
                cooldown_minutes=max(0, notifier.settings.alert_cooldown_minutes),
            )
            print(f"notified={','.join(sent) if sent else 'none'}")


def _cmd_price_forecast(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_price_forecast(
        days_ahead=args.days_ahead,
        lookback_days=args.lookback_days,
        segment=args.segment,
        limit=args.limit,
    )
    for row in rows:
        print(
            f"- {row['name']} ({row['sku']}): latest={row['latest_price']:.2f}, "
            f"forecast_{row['forecast_days']}d={row['forecast_price']:.2f}, "
            f"change={row['forecast_change_pct']:.1f}%, trend={row['trend']}, conf={row['confidence']:.2f}"
        )
    if args.json:
        _write_json_output(args.json, rows)


def _cmd_forecast_backtest(store: SQLiteStore, args: argparse.Namespace) -> None:
    report = store.backtest_price_forecast(
        days_ahead=args.days_ahead,
        lookback_days=args.lookback_days,
        segment=args.segment,
        min_train_points=args.min_train_points,
        use_daily=args.use_daily,
        max_skus=args.max_skus,
    )
    mape = report["overall_mape"]
    mape_text = "N/A" if mape is None else f"{mape:.2f}%"
    print(
        f"backtest: mape={mape_text}, samples={report['sample_count']}, "
        f"skus={report['sku_count']}, pass_lt15={report['target_mape_lt_15']}"
    )
    model_dist = report.get("model_distribution") or {}
    if model_dist:
        print("model_distribution:")
        for key, value in sorted(model_dist.items(), key=lambda x: x[1], reverse=True):
            print(f"- {key}: {value}")
    if args.json:
        _write_json_output(args.json, report)


def _cmd_category_seasonality(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_category_seasonality(years=args.years, segment=args.segment, limit=args.limit)
    for row in rows:
        print(
            f"- {row['category']}: peak={row['peak_month']}({row['peak_index']:.2f}), "
            f"trough={row['trough_month']}({row['trough_index']:.2f}), strength={row['seasonality_strength']:.2f}, "
            f"months={row['months_covered']}, points={row['points']}"
        )
    if args.json:
        _write_json_output(args.json, rows)


def _cmd_keyword_performance(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_keyword_performance(days=args.days, limit=args.limit)
    for row in rows:
        state = "ON" if row["enabled"] else "OFF"
        print(
            f"- [{state}] {row['keyword']}: drops={row['drop_hits']}, new={row['new_hits']}, "
            f"drop_total={row['drop_amount_total']:.2f}, avg_drop={row['avg_drop_pct']:.1f}%, score={row['performance_score']:.1f}"
        )
    if args.json:
        _write_json_output(args.json, rows)


def _cmd_category_insights(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.get_category_insights(segment=args.segment, limit=args.limit)
    for row in rows:
        avg = "N/A" if row["avg_price"] is None else f"{row['avg_price']:.2f}"
        print(
            f"- {row['category']}: products={row['product_count']}, avg={avg}, "
            f"null_ratio={row['null_price_ratio']:.2%}, unavailable={row['unavailable_count']}, "
            f"changed_7d={row['changed_skus_7d']}"
        )


def _cmd_alert_preview(service: TrackerService, args: argparse.Namespace) -> None:
    run_date = date.fromisoformat(args.date) if args.date else None
    preview = service.preview_alerts(
        run_date=run_date,
        min_drop_pct=args.min_drop_pct,
        min_drop_amount=args.min_drop_amount,
    )
    print(
        f"run_date={preview['run_date']}, drops={preview['drop_events']}, "
        f"new_products={preview['new_products']}, stock_events={preview['stock_events']}, "
        f"keyword_alerts={preview['keyword_alerts']}"
    )
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(preview, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved: {path}")


def _cmd_raw_audit(args: argparse.Namespace) -> None:
    report = audit_raw_payload_dir(args.path)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def _cmd_schema_drift_guard(args: argparse.Namespace) -> None:
    report = run_schema_drift_guard(
        raw_path=args.path,
        baseline_path=args.baseline,
        update_baseline=args.update_baseline,
    )
    print(
        f"status={report['status']}, current_fields={report['field_count_current']}, "
        f"baseline_fields={report['field_count_baseline']}, new={len(report['new_paths'])}, "
        f"missing={len(report['missing_paths'])}"
    )
    if report["new_paths"]:
        print("new_paths:")
        for item in report["new_paths"][:30]:
            print(f"- {item}")
    if report["missing_paths"]:
        print("missing_paths:")
        for item in report["missing_paths"][:30]:
            print(f"- {item}")
    if args.json:
        _write_json_output(args.json, report)


def _cmd_backfill(
    store: SQLiteStore,
    crawler: CostcoCrawler,
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if args.auto_days:
        report = backfill_missing_dates(
            store=store,
            crawler=crawler,
            raw_path=args.path,
            days=args.auto_days,
        )
        print(
            f"auto_days={args.auto_days}, missing_dates={len(report['missing_dates'])}, "
            f"runs={len(report['runs'])}"
        )
    else:
        if not args.start or not args.end:
            parser.error("backfill requires --start/--end or --auto-days")
        start = date.fromisoformat(args.start)
        end = date.fromisoformat(args.end)
        if end < start:
            parser.error("--end must be >= --start")
        report = backfill_from_raw(
            store=store,
            crawler=crawler,
            raw_path=args.path,
            start_date=start,
            end_date=end,
        )
        print(
            f"files_used={report['files_used']}, snapshots={report['snapshots_parsed']}, "
            f"new={report['new_products']}, updated={report['updated_products']}, "
            f"price_rows={report['inserted_price_rows']}"
        )
    if args.json:
        _write_json_output(args.json, report)


def _cmd_weekly_brief(store: SQLiteStore, args: argparse.Namespace) -> None:
    output = generate_weekly_brief(store, args.output, days=args.days)
    print(f"Weekly brief: {output}")


def _cmd_suggest_watchlist(store: SQLiteStore, args: argparse.Namespace) -> None:
    rows = store.suggest_watch_keywords(segment=args.segment, limit=args.limit)
    for row in rows:
        print(f"- {row['keyword']} (hits={row['hit_count']}, segment={row['segment']})")


def _cmd_dashboard(store: SQLiteStore, args: argparse.Namespace) -> None:
    output = generate_dashboard_html(store, args.output, days=args.days)
    print(f"Dashboard generated: {output}")


def _cmd_dashboard_v2(store: SQLiteStore, args: argparse.Namespace) -> None:
    output = generate_dashboard_v2_html(store, args.output, days=args.days, max_rows=args.max_rows)
    print(f"Dashboard V2 generated: {output}")


def _cmd_subscribe(store: SQLiteStore, args: argparse.Namespace) -> None:
    subcmd = args.subcmd
    if subcmd == "add":
        store.add_keyword_subscription(args.keyword, args.min_drop_pct, args.min_drop_amount)
        print(f"Added/updated subscription: {args.keyword}")
    elif subcmd == "list":
        rows = store.list_keyword_subscriptions()
        for row in rows:
            status = "ON" if row["enabled"] else "OFF"
            print(
                f"- #{row['id']} [{status}] {row['keyword']} "
                f"min_drop_pct={row['min_drop_pct']} min_drop_amount={row['min_drop_amount']}"
            )
    elif subcmd == "remove":
        removed = store.remove_keyword_subscription(args.target)
        print(f"Removed: {removed}")
    elif subcmd == "enable":
        updated = store.set_keyword_subscription_enabled(args.target, True)
        print(f"Enabled: {updated}")
    elif subcmd == "disable":
        updated = store.set_keyword_subscription_enabled(args.target, False)
        print(f"Disabled: {updated}")


def _cmd_alert_cooldown(store: SQLiteStore, args: argparse.Namespace) -> None:
    subcmd = args.subcmd
    if subcmd == "list":
        rows = store.list_alert_dispatch(limit=args.limit)
        for row in rows:
            print(
                f"- #{row['id']} {row['sent_at']} [{row['channel']}] {row['alert_key']} "
                f"hash={row['message_hash'] or ''}"
            )
    elif subcmd == "cleanup":
        removed = store.cleanup_alert_dispatch(older_than_days=args.days)
        print(f"Removed: {removed}")
    elif subcmd == "stats":
        since = (datetime.now() - timedelta(hours=args.hours)).isoformat(timespec="seconds")
        rows = store.conn.execute(
            """
            SELECT channel, alert_key, COUNT(*) AS c
            FROM alert_dispatch_log
            WHERE sent_at >= ?
            GROUP BY channel, alert_key
            ORDER BY c DESC, channel ASC
            """,
            (since,),
        ).fetchall()
        for row in rows:
            print(f"- [{row['channel']}] {row['alert_key']}: {row['c']}")


def _write_json_output(path: str, payload: object) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved: {target}")


def _notify_with_cooldown(
    store: SQLiteStore,
    notifier: Notifier,
    message: str,
    alert_key: str,
    cooldown_minutes: int,
) -> list[str]:
    channels = notifier.available_channels()
    if not channels:
        return []
    msg_hash = hashlib.sha1(message.encode("utf-8")).hexdigest()
    allowed: list[str] = []
    for channel in channels:
        blocked = store.is_alert_in_cooldown(
            alert_key=alert_key,
            channel=channel,
            cooldown_minutes=max(0, cooldown_minutes),
            message_hash=msg_hash,
        )
        if not blocked:
            allowed.append(channel)
    if not allowed:
        return []
    sent = notifier.notify(message, channels=allowed)
    for channel in sent:
        store.log_alert_dispatch(alert_key=alert_key, channel=channel, message_hash=msg_hash)
    return list(sent)


def _cmd_schedule(
    service: TrackerService,
    store: SQLiteStore,
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if args.run_once and args.until_next_run:
        parser.error("schedule options --run-once and --until-next-run are mutually exclusive")
    targets = _resolve_schedule_targets(parser, args)
    report_dir = Path(args.report_dir)

    def _job() -> None:
        run_label = datetime.now().strftime("%Y%m%d_%H%M%S")
        print(f"[{_now_label()}] Daily run started")

        raw_dir = _raw_run_dir(args.save_raw_dir)
        for target in targets:
            max_pages = args.max_pages if args.max_pages is not None else target.max_pages
            delay = args.delay if args.delay is not None else target.delay_seconds
            sort_key = args.sort or target.sort_key
            try:
                summary = service.crawl_category(
                    category_url=target.category_url,
                    category_name=target.category_name,
                    max_pages=max_pages,
                    delay_seconds=delay,
                    sort_key=sort_key,
                    raw_output_dir=raw_dir,
                )
                print(
                    f"[{_now_label()}] {target.category_name or target.category_url}: "
                    f"fetched={summary.fetched}, out={summary.out_of_stock}, restocked={summary.restocked}"
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[{_now_label()}] crawl_failed {target.category_name or target.category_url}: {exc}")

        try:
            drops, new_count, channels = service.compare_and_notify(
                min_drop_pct=args.min_drop_pct,
                min_drop_amount=args.min_drop_amount,
            )
            print(
                f"[{_now_label()}] alerts: drops={drops}, new={new_count}, "
                f"notified={','.join(channels) if channels else 'none'}"
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[{_now_label()}] compare_notify_failed: {exc}")

        try:
            summary_channels = service.send_daily_summary()
            print(f"[{_now_label()}] summary_notified={','.join(summary_channels) if summary_channels else 'none'}")
        except Exception as exc:  # noqa: BLE001
            print(f"[{_now_label()}] summary_failed: {exc}")

        try:
            changes, new_products = store.compare_yesterday_today(run_date=date.today())
            report = build_daily_report(date.today(), changes, new_products, top_n=100)
            json_path = write_report_json(report, report_dir / f"daily_{run_label}.json")
            md_path = write_report_markdown(report, report_dir / f"daily_{run_label}.md")
            print(f"[{_now_label()}] report files: {json_path}, {md_path}")
        except Exception as exc:  # noqa: BLE001
            print(f"[{_now_label()}] report_failed: {exc}")

    print(f"Scheduler started, daily at {args.time}, targets={len(targets)}, db={Path(store.db_path)}")
    if args.run_once:
        _job()
        print(f"[{_now_label()}] schedule run-once completed")
        return
    if args.until_next_run:
        run_daily(_job, at_time=args.time, stop_after_run=True)
        print(f"[{_now_label()}] schedule until-next-run completed")
        return
    run_daily(_job, at_time=args.time)


def _resolve_schedule_targets(parser: argparse.ArgumentParser, args: argparse.Namespace) -> list[CrawlTarget]:
    if args.config:
        targets = load_targets(args.config)
        if targets:
            return targets
        parser.error("config has no enabled targets")

    category_urls: list[str] = args.category_url or []
    if not category_urls:
        parser.error("schedule requires --config or at least one --category-url")

    names = args.category_name or []
    names = names + [None] * (len(category_urls) - len(names))
    targets: list[CrawlTarget] = []
    for url, name in zip(category_urls, names):
        targets.append(
            CrawlTarget(
                category_url=url,
                category_name=name,
                max_pages=args.max_pages if args.max_pages is not None else 1,
                delay_seconds=args.delay if args.delay is not None else 1.0,
                sort_key=args.sort or "relevance",
            )
        )
    return targets


def _raw_run_dir(raw_root: str | None) -> str | None:
    if not raw_root:
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return str(Path(raw_root) / stamp)


def _now_label() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _extract_category_code_from_target_url(url: str) -> str | None:
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    if "q" in params and params["q"]:
        q = params["q"][0]
        marker = ":category:"
        if marker in q:
            return q.split(marker, 1)[1].strip() or None
    if "category" in params and params["category"]:
        return params["category"][0].strip() or None
    return None


if __name__ == "__main__":
    main()
