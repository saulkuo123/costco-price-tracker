from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from datetime import date, datetime

from . import pricedb
from .catalog import (
    DEFAULT_MAX_REQUESTS,
    MIN_DELAY_SECONDS,
    CatalogCrawler,
    format_zh_summary,
)
from .site import build_site, create_server

SORT_CHOICES = ["relevance", "price-asc", "price-desc", "name-asc", "name-desc", "newest"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="costco-tracker",
        description="Costco Taiwan catalog, price and stock history, and static site",
    )
    parser.add_argument("--db", help="SQLite price database path")
    sub = parser.add_subparsers(dest="command", required=True)

    crawl_all = sub.add_parser(
        "crawl-all",
        help="Crawl full Costco Taiwan catalog into a compressed JSONL snapshot",
    )
    crawl_all.add_argument("--out", default=pricedb.DEFAULT_SNAPSHOTS, help="Output directory for snapshots")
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
        help="允許移除來源缺少的已入庫批次、替換和快照不符的批次，或取代無本專案識別碼的毀損 SQLite",
    )
    db_events.add_argument("--days", type=int, default=7, help="查詢天數（含基準日）")
    db_events.add_argument("--type", choices=pricedb.EVENT_TYPES, help="事件類型")
    db_events.add_argument("--date", type=date.fromisoformat, help="基準日 YYYY-MM-DD（預設台北今天）")

    site = sub.add_parser("build-site", help="建立好市多買物筆記靜態網站")
    site.add_argument("--db", dest="price_db", help="價格資料庫路徑（預設 data/prices.db）")
    site.add_argument("--out", default="site/", help="網站輸出目錄")
    site.add_argument("--date", help="台北基準日 YYYY-MM-DD（預設最近抓取日）")
    site.add_argument("--images", default="remote", help="圖片模式 remote 或 none")

    serve = sub.add_parser("serve", help="在本機預覽網站（瀏覽器不留存舊頁面）")
    serve.add_argument("--dir", default="site/", help="網站目錄")
    serve.add_argument("--port", type=int, default=8000, help="連接埠（預設 8000）")

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "build-site":
        exit_code = _cmd_build_site(args)
    elif args.command == "serve":
        exit_code = _cmd_serve(args)
    elif args.command == "crawl-all":
        exit_code = _cmd_crawl_all(parser, args)
    else:
        exit_code = _cmd_price_db(parser, args)
    if exit_code:
        sys.exit(exit_code)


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


def _cmd_serve(args: argparse.Namespace) -> int:
    try:
        server = create_server(args.dir, args.port)
    except (OSError, ValueError, OverflowError) as exc:
        print(f"無法啟動預覽：{exc}", file=sys.stderr)
        return 1
    with server:
        print(f"網站預覽：http://127.0.0.1:{server.server_address[1]}/（按 Ctrl+C 停止）", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    main()
