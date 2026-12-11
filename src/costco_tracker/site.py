"""Build the 購物小報 static site from the read-only price database."""

from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time as clock
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from .pricedb import DEFAULT_SNAPSHOTS, TAIPEI, PriceDB

ASSETS = Path(__file__).with_name("site_assets")
SITE_NAME = "好市多買物筆記"
_CODE = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,63}", re.ASCII)
_COSTCO = "www.costco.com.tw"
_SITE_MARKER = ".costco-site"
_SHELF_MAX = 60
_RECENT_DAYS = 7
_STAGING_MAX_AGE = 3600
_NAME_UNIT = re.compile(r"(?:[Xx×] )?\d+(?:[.,]\d+)?(?:公克|公斤|公升|毫升|公分|英吋|吋|件|個|瓶|包|入|顆|片|抽|粒|組|歲)")
_FALLBACK = '''<div class="image-fallback" role="img" aria-label="暫無商品照片">
  <svg viewBox="0 0 32 32" width="26" height="26" fill="none" aria-hidden="true">
    <path d="M5 10.5 16 5l11 5.5V22l-11 5.5L5 22V10.5Zm0 0L16 16l11-5.5M16 16v11.5M10.5 7.8l11 5.4"
      stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
  </svg><span>暫無照片</span></div>'''
_STOCK = {"inStock": "有貨", "outOfStock": "缺貨", "lowStock": "庫存偏低"}

Row = dict[str, Any]


@dataclass
class SiteProduct:
    code: str
    name: str
    english_name: str | None
    image: str | None
    url: str | None
    unit: str | None
    pickup_only: bool
    history: list[Row]
    delisted: str | None
    current: Row = field(init=False)
    delta: float | None = None
    saving: float | None = None
    end: str | None = None
    low_status: str | None = None
    out_since: str | None = None

    def __post_init__(self) -> None:
        self.current = self.history[-1] if self.history else {}

    @property
    def price(self) -> float | None:
        return self.current.get("price")

    @property
    def stock(self) -> str | None:
        return self.current.get("stock_status")


@dataclass(frozen=True)
class BuildResult:
    products: int
    reference: date
    skipped_codes: tuple[str, ...]


def _costco_url(url: str | None) -> str | None:
    if not url or any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url):
        return None
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme == "https" and parsed.hostname == _COSTCO
            and parsed.port in {None, 443} and parsed.username is None and parsed.password is None
        ):
            return urlunsplit(("https", _COSTCO, parsed.path, parsed.query, parsed.fragment))
    except ValueError:
        return None
    return None


def _text(value: object) -> str:
    return escape(str(value))


def _name(name: str) -> str:
    return _NAME_UNIT.sub(lambda match: f'<span class="unbroken">{match[0]}</span>', _text(name))


def _num(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _money(value: float | None) -> str:
    return "價格未公開" if value is None else "$" + _num(value)


def _short(day: str) -> str:
    return f"{int(day[5:7])}/{int(day[8:10])}"


def _comparison(reference: date, previous: str | None) -> str:
    if previous is None:
        return ""
    if date.fromisoformat(previous).toordinal() == reference.toordinal() - 1:
        return "較前日"
    return f"較前次紀錄（{previous.replace('-', '/')}）"


def _date(day: str | None) -> str:
    if not day:
        return "尚無資料"
    return f'<time datetime="{_text(day)}">{_text(day.replace("-", "/"))}</time>'


def _write_json(path: Path, value: object) -> None:
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    path.write_text(payload.translate({
        ord("<"): r"\u003c", ord(">"): r"\u003e", ord("&"): r"\u0026",
        0x2028: r"\u2028", 0x2029: r"\u2029",
    }) + "\n", encoding="utf-8")


def _photo(product: SiteProduct, alt: str = "") -> str:
    if not product.image:
        return f'<div class="photo missing">{_FALLBACK}</div>'
    return (
        f'<div class="photo"><img src="{_text(product.image)}" alt="{_text(alt)}" width="360" height="360"'
        ' loading="lazy" decoding="async" referrerpolicy="no-referrer">'
        f'<div class="photo-placeholder" hidden>{_FALLBACK}</div></div>'
    )


def _layout(page: str, title: str, body: str, data_date: str | None, images: str) -> str:
    root = "../" if page == "product" else ""
    remote = " https://www.costco.com.tw" if images == "remote" else ""
    policy = (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        f"img-src 'self'{remote}; base-uri 'none'; object-src 'none'; form-action 'self'"
    )
    home_current = ' aria-current="page"' if page == "home" else ""
    compare_current = ' aria-current="page"' if page == "compare" else ""
    chart = f'<script src="{root}assets/chart.js" defer></script>' if page != "home" else ""
    return f'''<!doctype html>
<html lang="zh-Hant-TW">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="{policy}">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <title>{_text(title)}｜{SITE_NAME}</title>
  <link rel="stylesheet" href="{root}assets/base.css">
  <link rel="stylesheet" href="{root}assets/style.css">
  {chart}
  <script src="{root}assets/site.js" defer></script>
</head>
<body class="a" data-page="{page}">
  <a class="skip" href="#main">跳到主要內容</a>
  <header><div class="wrap site-head">
    <a class="brand" href="{root}index.html"><span class="site-name">{SITE_NAME}</span></a>
    <nav aria-label="主要導覽">
      <a href="{root}index.html"{home_current}>找商品</a>
      <a href="{root}compare.html"{compare_current}>比價格</a>
    </nav>
  </div></header>
  <main class="wrap" id="main" tabindex="-1">{body}</main>
  <footer><div class="wrap site-foot">
    <div><p class="footer-name">{SITE_NAME}</p><p>非官方網站，與好市多無關</p></div>
    <div><p>價格為好市多線上價格，賣場價格可能不同。</p><p>資料日期 {_date(data_date)}</p></div>
  </div></footer>
</body>
</html>
'''


def _discount(product: SiteProduct) -> str:
    percent = round(product.saving / product.current["base_price"] * 100)
    return f"省 {_money(product.saving)}" + (f"（約 {percent}%）" if percent else "")


def _card(product: SiteProduct, section: str, comparison: str) -> str:
    meta = []
    regular = ""
    if section == "drops":
        meta.append(("delta", f"{comparison}降 {_money(-product.delta)}"))
    if section in {"deals", "ending"}:
        meta.append(("delta", _discount(product)))
        if product.end:
            meta.append(("ends", f"{_short(product.end)} 截止"))
        regular = f'<span class="was">原價 {_money(product.current["base_price"])}</span>'
    if product.delisted:
        meta.append(("stock-text", f"{_short(product.delisted)} 下架"))
    elif product.stock == "outOfStock":
        meta.append(("stock-text", "線上缺貨"))
    elif section == "restocked":
        meta.append(("delta", "恢復供貨"))
    detail = "".join(f'<span class="{cls}">{_text(label)}</span>' for cls, label in meta)
    price_class = "item-price" if product.price is not None else "private-price"
    return f'''<li class="item"><a class="item-link" href="p/{quote(product.code, safe='')}.html">
      {_photo(product)}
      <div class="item-copy"><span class="item-name">{_name(product.name)}</span><div class="item-meta">{detail}</div></div>
      <div class="item-amount"><strong class="{price_class}">{_money(product.price)}</strong>{regular}</div>
    </a></li>'''


def _shelf(
    key: str, heading: str, entries: list[SiteProduct], empty: str, comparison: str,
    *, limit: int = 3, layout: str = "", note: str = "",
) -> str:
    def items(products: list[SiteProduct]) -> str:
        return '<ul class="item-list">' + "".join(_card(product, key, comparison) for product in products) + "</ul>"

    shown = items(entries[:limit]) if entries else f'<p class="shelf-empty">{empty}</p>'
    more = entries[limit:_SHELF_MAX]
    if more:
        hidden_count = len(entries) - _SHELF_MAX
        tail = f'<a class="shelf-search" href="#search">搜尋其餘 {hidden_count:,} 項</a>' if hidden_count > 0 else ""
        summary = f"展開 {len(more):,} 項" if tail else f"展開其餘 {len(more):,} 項"
        shown += f'<details class="more"><summary>{summary}</summary>{items(more)}{tail}</details>'
    subtitle = f"<p>{note}</p>" if note else ""
    return f'<section class="shelf {layout}" id="{key}"><div class="shelf-heading"><h2>{heading}</h2>{subtitle}</div>{shown}</section>'


def _search_form() -> str:
    return '''<form role="search" class="search-form" action="index.html" autocomplete="off">
      <label for="search" class="sr-only">輸入商品名稱或品號</label>
      <input id="search" name="q" type="search" placeholder="輸入商品名稱或品號">
      <button type="submit">搜尋</button>
    </form>'''


def _home(
    sections: dict[str, list[SiteProduct]], reference: date, data_date: str | None,
    previous: str | None, mature: bool,
) -> str:
    comparison = _comparison(reference, previous)
    drops = sections["drops"]
    if drops:
        hero = drops[0]
        lead = f'''<article class="lead-story"><a href="p/{quote(hero.code, safe='')}.html">
          <div class="lead-image">{_photo(hero)}</div>
          <div class="lead-copy"><p class="lead-label">今日降最多</p><h2>{_name(hero.name)}</h2>
            <div class="lead-figures"><strong>{_money(hero.price)}</strong>
              <span class="delta">{comparison}降 {_money(-hero.delta)}</span></div>
            <span class="lead-link">看價格紀錄</span>
          </div>
        </a></article>'''
    else:
        if data_date != reference.isoformat():
            headline = "今日尚無抓取紀錄"
        else:
            headline = "今日沒有降價紀錄" if previous else "價格紀錄剛開始累積"
        lead = f'<div class="lead-story lead-empty"><h2>{headline}</h2></div>'
    note = "有前次紀錄後即可比較"
    if previous:
        note = f'和 {previous.replace("-", "/")} 的線上價格相比' if comparison == "較前日" else comparison
    end_day = date.fromordinal(min(date.max.toordinal(), reference.toordinal() + 3)).isoformat()
    ending_note = f"3 天內截止（至 {_short(end_day)}）"
    shelves = (
        ("drops", "今日降價", drops[1:], "其餘商品沒有降價紀錄" if drops else "今日沒有降價紀錄", 3, "", note),
        ("ending", "即將到期", sections["ending"], "未查到三天內到期的優惠", 3, "", ending_note),
        ("deals", "正在特價", sections["deals"], "未查到正在特價的商品", 4, "a-grid", "依折扣幅度排列"),
        ("new_arrivals", "新上架", sections["new_arrivals"], "今日未查到新上架商品", 2, "", ""),
        ("restocked", "到貨了", sections["restocked"], "今日未查到補貨商品", 2, "", ""),
        ("out_of_stock", "最近缺貨", sections["out_of_stock"], "近 7 天無新增缺貨商品", 2, "", "近 7 天"),
        ("delisted", "下架", sections["delisted"], "近 7 天無下架紀錄", 2, "", "近 7 天"),
    )
    rendered = [
        _shelf(key, heading, entries, empty, comparison, limit=limit, layout=layout, note=note)
        for key, heading, entries, empty, limit, layout, note in shelves
    ]
    lows = _shelf("lows", "歷史新低", sections["lows"], "目前沒有符合的商品", comparison, layout="a-lows") if mature else ""
    return f'''
      <section class="a-hero">
        <div class="hero-copy">
          <p class="edition">{_date(reference.isoformat())} 購物小報</p>
          <h1><span class="home-headline">今天買，<br>有省嗎？</span><span class="search-headline" hidden>查好市多價格</span></h1>
          <p class="hero-description">查好市多線上價格，看今天降了多少、特價到哪天。</p>
          {_search_form()}
          <p class="disclaimer">非官方網站，與好市多無關</p>
        </div>
        {lead}
      </section>
      <section class="search-results" id="results" hidden aria-labelledby="search-title"></section>
      <div class="a-top-shelves">{''.join(rendered[:2])}</div>
      {rendered[2]}{lows}
      <div class="a-bottom-shelves">{''.join(rendered[3:])}</div>'''


def _crumbs(label: str, root: str) -> str:
    return f'''<nav class="crumbs" aria-label="目前位置"><a href="{root}index.html">回商品首頁</a>
      <span>{label}</span><span class="disclaimer">非官方網站，與好市多無關</span></nav>'''


def _verdict(product: SiteProduct, comparison: str) -> tuple[str, str]:
    if product.delisted:
        return "商品已下架", f"自 {product.delisted.replace('-', '/')} 起下架。下方保留最後的價格與庫存紀錄。"
    if not product.history:
        return "尚無商品紀錄", "截至資料日期，還沒有這項商品的價格或庫存紀錄。"
    if product.stock == "outOfStock":
        return "線上缺貨", "可以等補貨再看價格。"
    if product.price is None:
        return "先查看商品頁", "目前沒有可用的線上售價。"
    if product.low_status == "new":
        return "歷史新低", "這次的線上售價低於先前所有價格紀錄。"
    if product.low_status == "tie":
        return "追平紀錄最低價", "這次的線上售價和過去最低的紀錄相同。"
    deadline = f"活動到 {_short(product.end)}。" if product.end else ""
    if product.delta is not None and product.delta < 0:
        headline = "比昨天便宜" if comparison == "較前日" else "比前次紀錄便宜"
        if product.saving:
            headline = "有打折，" + headline
        return headline, f"{comparison}降 {_money(-product.delta)}。" + deadline
    if product.saving:
        return f"現在買比原價省 {_money(product.saving)}", deadline
    if product.delta is not None and product.delta > 0:
        headline = "比昨天貴" if comparison == "較前日" else "比前次紀錄貴"
        return headline, f"{comparison}漲 {_money(product.delta)}，可以再觀察。"
    return "可以再觀察", "目前未見促銷。"


def _facts(product: SiteProduct) -> str:
    current = product.current
    rating, count = current.get("average_rating"), current.get("review_count")
    review = f"<strong>{_num(rating)} / 5</strong>" if rating is not None else "評分未公開"
    if count is not None:
        review += f" <span>（{count:,} 則評價）</span>"
    unit_price = current.get("price_per_unit")
    unit = f"{_money(unit_price)}／{_text(product.unit)}" if unit_price is not None and product.unit else "未公開"
    end = _date(product.end) if product.end else "未公開" if product.saving else "目前無優惠"
    pickup = "<div><dt>購買方式</dt><dd>僅限賣場取貨</dd></div>" if product.pickup_only else ""
    return f'''<dl class="facts">
      <div><dt>評分</dt><dd>{review}</dd></div>
      <div><dt>單位價格</dt><dd>{unit}</dd></div>
      <div><dt>優惠截止</dt><dd>{end}</dd></div>{pickup}
    </dl>'''


def _stock_history(product: SiteProduct) -> str:
    rows = []
    for point in product.history:
        day, stock = point["date"], point["stock_status"]
        cls = "available" if stock in {"inStock", "lowStock"} else "unavailable" if stock == "outOfStock" else ""
        label = _STOCK.get(stock, "庫存未公開")
        rows.append(f'<li>{_date(day)}<span class="stock-indicator {cls}">{label}</span></li>')
    if not rows:
        timeline = '<p class="shelf-empty">尚無庫存紀錄</p>'
    else:
        timeline = f'<ol class="stock-timeline">{"".join(rows)}</ol>'
    return f'<section class="inventory"><h2>線上庫存紀錄</h2>{timeline}</section>'


def _product(product: SiteProduct, reference: date, previous: str | None, mature: bool) -> str:
    comparison = _comparison(reference, previous)
    headline, explanation = _verdict(product, comparison)
    regular = product.current.get("base_price")
    regular_label = _money(regular) if regular is not None else "未公開"
    price_class = "price-figure" if product.price is not None else "price-unpublished"
    status = "已下架" if product.delisted else _STOCK.get(product.stock, "庫存未公開")
    if product.stock in {"inStock", "lowStock", "outOfStock"} and not product.delisted:
        status = "線上" + status
    dot = "available" if product.stock in {"inStock", "lowStock"} and not product.delisted else ""
    price_date = product.current.get("date")
    date_label = "資料日期" if price_date == reference.isoformat() else "最後觀測"
    price_label = "最後紀錄售價" if price_date and (product.delisted or price_date != reference.isoformat()) else "線上售價"
    link = (
        f'<a class="official-link" href="{_text(product.url)}" target="_blank" rel="noopener noreferrer">'
        '前往好市多商品頁 <span aria-hidden="true">↗</span></a>'
    ) if product.url else ""
    compare = (
        f'<a class="secondary" href="../compare.html?ids={quote(product.code, safe="")}">比較價格</a>'
        if any(point["price"] is not None for point in product.history) else ""
    )
    actions = f'<div class="product-actions">{link}{compare}</div>' if link or compare else ""
    note = "" if mature else '<p class="history-note">價格紀錄剛開始累積。</p>'
    return f'''{_crumbs("商品價格", "../")}
      <div class="a-product-hero">
        <div class="product-picture a-product-picture">{_photo(product, product.name)}</div>
        <div class="a-product-info">
          <div class="product-title"><p>品號 {_text(product.code)}
            <span class="product-date">{date_label} {_date(price_date)}</span></p>
            <h1>{_name(product.name)}</h1>
            <span class="online-stock"><span aria-hidden="true" class="status-dot {dot}"></span>{status}</span>
          </div>
          <div class="price-block"><div><span>{price_label}</span><strong class="{price_class}">{_money(product.price)}</strong></div>
            <div class="regular-price"><span>原價</span><strong>{regular_label}</strong></div>
          </div>
          <div class="verdict"><p>購買建議</p><h2>{headline}</h2><p>{explanation}</p></div>
          {actions}
        </div>
      </div>
      <div class="a-product-bottom">
        <div><figure class="chart-panel" data-code="{_text(product.code)}"><figcaption class="chart-heading"><h2>價格歷史</h2></figcaption>
          <p class="chart-empty">載入價格紀錄中</p><noscript>請啟用 JavaScript 以查看價格紀錄。</noscript></figure>{note}</div>
        <aside class="a-product-aside"><h2>商品資訊</h2>{_facts(product)}{_stock_history(product)}</aside>
      </div>'''


def _compare() -> str:
    return f'''{_crumbs("比較價格", "")}
      <div class="compare-heading"><h1>把價格放在一起看</h1><p>最多比較 4 項商品的線上售價。</p></div>
      <div class="compare-layout">
        <div class="compare-pick">
          <h2>比較商品 <span class="compare-count"></span></h2>
          <div class="selected-products"></div>
          <form class="compare-form" role="search" autocomplete="off">
            <label for="compare-search">加入商品</label>
            <div class="search-form"><input id="compare-search" name="q" type="search" placeholder="名稱或品號">
              <button type="submit">搜尋</button></div>
          </form>
          <div class="compare-results" aria-live="polite"></div>
        </div>
        <figure class="chart-panel compare-chart"><figcaption class="chart-heading"><h2>價格走勢比較</h2></figcaption>
          <noscript>請啟用 JavaScript 以比較價格。</noscript></figure>
      </div>'''


def _active_saving(point: Row, reference: str) -> float | None:
    price, base = point.get("price"), point.get("base_price")
    start, end = point.get("promo_start_date"), point.get("promo_end_date")
    if price is None or base is None or price >= base:
        return None
    if (start and start > reference) or (end and end < reference):
        return None
    return base - price


def _site_products(
    db: PriceDB, reference: date, previous: str | None,
    run_dates: dict[int, str], full: list[int], mature: bool, rejected: list[str],
) -> Iterator[tuple[SiteProduct, set[str]]]:
    today = reference.isoformat()
    days = min(_RECENT_DAYS, reference.toordinal())
    recent_start = (reference - timedelta(days=days - 1)).isoformat()
    events = db.recent_events(reference, days)
    arrivals = {event["code"] for event in events if event["type"] == "new_arrival" and event["crawl_date"] == today}
    stock_events = {}
    for event in events:
        if event["type"] == "out_of_stock":
            stock_events.setdefault(event["code"], event["crawl_date"])
    lows = {row["code"]: row for row in db.current_all_time_lows(reference)} if mature else {}
    codes = set()
    for meta in db.all_products():
        code = meta["code"]
        if not _CODE.fullmatch(code) or code.lower() in codes:
            rejected.append(code)
            continue
        codes.add(code.lower())
        daily, delisted = db.site_product_timeline(code, run_dates, full)
        product = SiteProduct(
            code=code, name=meta["name"] or f"商品 {code}", english_name=meta["english_name"],
            image=_costco_url(meta["image_url"]), url=_costco_url(meta["url"]), unit=meta["unit_type"],
            pickup_only=meta["warehouse_pickup_only"], history=daily, delisted=delisted,
        )
        flags = set()
        if delisted and delisted >= recent_start:
            flags.add("delisted")
        if daily and not delisted:
            product.saving = _active_saving(product.current, today)
            product.end = product.current.get("promo_end_date") if product.saving else None
            if product.stock == "outOfStock" and code in stock_events:
                product.out_since = stock_events[code]
                flags.add("out_of_stock")
            low = lows.get(code)
            if low is not None and low["price"] == product.price:
                if product.current["price_repeated"] or low["prior_low"] == product.price:
                    product.low_status = "tie"
                elif low["prior_low"] is not None:
                    product.low_status = "new"
                    flags.add("lows")
            if code in arrivals and daily[-1]["date"] == today:
                flags.add("new_arrivals")
            if len(daily) > 1 and daily[-1]["date"] == today and daily[-2]["date"] == previous:
                before = daily[-2]
                if before["price"] is not None and product.price is not None:
                    product.delta = product.price - before["price"]
                    if product.delta < 0:
                        flags.add("drops")
                if before["stock_status"] == "outOfStock" and product.stock in {"inStock", "lowStock"}:
                    flags.add("restocked")
        yield product, flags


def _chart_data(product: SiteProduct) -> Row:
    rows = [
        [point["date"], point["price"], point["base_price"], int(point["break_before"])]
        for point in product.history
    ]
    bands = []
    for point in product.history:
        day = point["date"]
        start, end = point["promo_start_date"], point["promo_end_date"]
        if not start or not end or _active_saving(point, day) is None:
            continue
        observed = datetime.combine(date.fromisoformat(day), time.min, TAIPEI)
        start_ms = int(observed.timestamp() * 1000)
        end_ms = int((observed + timedelta(days=1)).timestamp() * 1000) if observed.date() != date.max else start_ms + 86_400_000
        if bands and start_ms == bands[-1][1]:
            bands[-1][1] = end_ms
        else:
            bands.append([start_ms, end_ms])
    return {"rows": rows, "promos": bands}


def _build(db: PriceDB, stage: Path, reference: date | None, images: str) -> BuildResult:
    calendar = db.site_calendar()
    if not calendar:
        raise ValueError("價格資料庫沒有抓取紀錄。")
    reference = reference or date.fromisoformat(calendar[-1]["crawl_date"])
    today = reference.isoformat()
    selected = [run for run in calendar if run["crawl_date"] <= today]
    run_dates = {run["run_no"]: run["crawl_date"] for run in selected}
    full = [run["run_no"] for run in selected if run["full_membership"]]
    previous = next((day for day in reversed(run_dates.values()) if day < today), None)
    mature = len({run["crawl_date"] for run in selected if run["complete"]}) >= 30
    data_date = next(reversed(run_dates.values()), None)
    shutil.copytree(ASSETS, stage / "assets")
    (stage / "p").mkdir()
    history_dir = stage / "data" / "history"
    history_dir.mkdir(parents=True)
    sections = defaultdict(list)
    index = []
    skipped = []
    for product, flags in _site_products(db, reference, previous, run_dates, full, mature, skipped):
        if images == "none":
            product.image = None
        for key in flags:
            sections[key].append(product)
        if product.saving:
            sections["deals"].append(product)
            if product.end and (date.fromisoformat(product.end) - reference).days <= 3:
                sections["ending"].append(product)
        chart = _chart_data(product)
        _write_json(history_dir / f"{product.code}.json", chart)
        markup = _layout("product", product.name, _product(product, reference, previous, mature), data_date, images)
        (stage / "p" / f"{product.code}.html").write_text(markup, encoding="utf-8")
        row = {"code": product.code, "name": product.name}
        optional = {
            "english": product.english_name, "price": product.price, "image": product.image,
            "status": "已下架" if product.delisted else "線上缺貨" if product.stock == "outOfStock" else None,
            "end": product.end, "comparable": True if any(r[1] is not None for r in chart["rows"]) else None,
        }
        row.update((key, value) for key, value in optional.items() if value is not None)
        index.append(row)
    sections["drops"].sort(key=lambda product: (product.delta, product.code))
    sections["deals"].sort(key=lambda product: (-product.saving / product.current["base_price"], -product.saving, product.code))
    sections["ending"].sort(key=lambda product: (product.end, -product.saving, product.code))
    sections["out_of_stock"].sort(key=lambda product: product.out_since, reverse=True)
    sections["delisted"].sort(key=lambda product: product.delisted, reverse=True)
    _write_json(stage / "data" / "products.json", index)
    home = _home(sections, reference, data_date, previous, mature)
    (stage / "index.html").write_text(_layout("home", "首頁", home, data_date, images), encoding="utf-8")
    (stage / "compare.html").write_text(_layout("compare", "比較價格", _compare(), data_date, images), encoding="utf-8")
    (stage / _SITE_MARKER).write_text("costco-tracker static site\n", encoding="utf-8")
    return BuildResult(len(index), reference, tuple(skipped))


def _is_marked_output(out: Path) -> bool:
    """Validate the target and distinguish a marked site from an empty path."""
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise ValueError("網站輸出路徑必須是一般目錄。")
    try:
        if stat.S_ISREG((out / _SITE_MARKER).lstat().st_mode):
            return True
    except FileNotFoundError:
        pass
    try:
        if next(out.iterdir(), None) is not None:
            raise ValueError(f"網站輸出目錄已有內容且沒有 {_SITE_MARKER} 標記，請指定空目錄。")
    except FileNotFoundError:
        pass
    return False


def _check_protected_output(out: Path, db: Path) -> None:
    resolved = out.resolve()
    roots = set()
    for start in (Path.cwd(), ASSETS.resolve()):
        root = next((parent for parent in (start, *start.parents) if (parent / ".git").exists()), None)
        if root is not None:
            roots.add(root)
    db_dirs = {db.parent, db.resolve().parent}
    targets = [
        (Path.home(), "使用者家目錄"),
        *((directory, "價格資料庫目錄") for directory in sorted(db_dirs)),
        *((directory / Path(DEFAULT_SNAPSHOTS).name, "快照目錄") for directory in sorted(db_dirs)),
        (Path.cwd() / DEFAULT_SNAPSHOTS, "快照目錄"),
        (ASSETS.resolve(), "網站原始檔目錄"),
        *((root / DEFAULT_SNAPSHOTS, "快照目錄") for root in sorted(roots)),
        *((root, "版本庫根目錄") for root in sorted(roots)),
    ]
    for target, label in targets:
        if Path(os.path.abspath(target)).is_relative_to(out) or target.resolve().is_relative_to(resolved):
            raise ValueError(f"網站輸出目錄不可等於或包含{label}。")


def _prune_staging(parent: Path, prefix: str, db: Path) -> None:
    cutoff = clock.time() - _STAGING_MAX_AGE
    for path in parent.iterdir():
        if not path.name.startswith(prefix) or path.name == prefix:
            continue
        try:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_mtime >= cutoff:
                continue
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            if exc.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
                continue
            raise
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            try:
                _check_protected_output(path, db)
            except ValueError:
                continue
            if os.path.samestat(os.fstat(fd), path.lstat()):
                shutil.rmtree(path)
        except FileNotFoundError:
            continue
        finally:
            os.close(fd)


def _publish(stage: Path, out: Path) -> None:
    if not _is_marked_output(out):
        # Plain rename can replace an empty directory but cannot overwrite
        # contents added since validation.
        stage.rename(out)
        return

    # POSIX rename cannot replace a nonempty directory. Exchange the two
    # directory entries in one filesystem operation while readers use out.
    libc = ctypes.CDLL(None, use_errno=True)
    source, target = os.fsencode(stage), os.fsencode(out)
    if sys.platform == "darwin":
        result = libc.renamex_np(source, target, 0x00000002)  # RENAME_SWAP
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, source, -100, target, 0x00000002)  # AT_FDCWD, RENAME_EXCHANGE
    else:
        raise ValueError("此平台不支援原子替換既有網站目錄。")
    if result != 0:
        raise OSError(ctypes.get_errno(), "無法替換網站目錄", str(out))


def build_site(
    db_path: str | Path, out_path: str | Path, *, reference: date | None = None, images: str = "remote",
) -> BuildResult:
    if images not in {"remote", "none"}:
        raise ValueError("圖片模式須為 remote 或 none。")
    out = Path(os.path.abspath(out_path))
    db_path = Path(os.path.abspath(db_path))
    _check_protected_output(out, db_path)
    _is_marked_output(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    prefix = f".{out.name}.build-"
    _prune_staging(out.parent, prefix, db_path)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=out.parent, ignore_cleanup_errors=True) as scratch:
        # Keep the replacement inside its staging container so a successful
        # exchange leaves the old site in a directory we already own.
        stage = Path(scratch) / "site"
        stage.mkdir()
        fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with PriceDB(db_path) as db:
                result = _build(db, stage, reference, images)
            _check_protected_output(out, db_path)
            _publish(stage, out)
        finally:
            os.close(fd)
    return result
