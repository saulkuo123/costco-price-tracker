from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from datetime import date, datetime
from pathlib import Path
from urllib.request import urlopen

import pytest
from bs4 import BeautifulSoup

from costco_tracker import site
from costco_tracker.pricedb import PriceDB, TAIPEI, ingest_directory
from test_pricedb import cli_status, filler, product, snapshot


def read_html(path: Path):
    return BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")


def history(out: Path, code: str):
    return json.loads(read_html(out / "p" / f"{code}.html").select_one("figure")["data-history"])


def urls(section):
    return [tag["href"] for tag in section.select(".item-link")]


def test_home_sections_use_last_daily_prices_and_visible_discounts(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    promo = {"promo_start": "2026-12-02T16:00:00Z", "promo_end": "2026-12-06T23:59:59+08:00"}
    background = filler(50)
    before = [
        product("lead", price=1000),
        product("drop", price=120),
        product("restock", stock_status="outOfStock"),
        product("missing"),
        product("out"),
        product("ending", **promo),
        product("flat", discount_amount=300, **promo),
        product("hidden", hide_price=True, price=25, **promo),
    ]
    snapshot(folder, 1, *before, *background)
    snapshot(folder, 2, *before[:3], *before[4:], *background)
    after = [
        product("lead", price=700, base_price=1000),
        product("drop", price=110),
        product("restock"),
        product("out", stock_status="outOfStock"),
        product("ending", price=50, **promo),
        product("flat", discount_amount=300, **promo),
        product("hidden", hide_price=True, price=25, **promo),
        product("null", price=None, **promo),
        product("expired", price=25, **(promo | {"promo_end": "2026-12-02T20:00:00+08:00"})),
    ]
    snapshot(folder, 4, *after, *background, hour=10)
    snapshot(folder, 4, *(after[:1] + [product("drop", price=115)] + after[2:]), *background, hour=15)
    assert ingest_directory(folder, db).ingested == 4

    assert cli_status("build-site", "--db", str(db), "--out", str(out)) == 0
    home = read_html(out / "index.html")
    # 依降價比例排序：ending 降 50%，lead 降 30%（金額較大但比例較小）
    assert home.select_one(".lead-story a")["href"] == "p/ending.html"
    assert home.select_one(".lead-story .delta").text == "3 天內降 $50（50%）"
    assert urls(home.select_one("#drops")) == ["p/lead.html", "p/drop.html"]
    assert home.select_one('#drops [href="p/drop.html"] .delta').text == "3 天內降 $5（4%）"
    assert urls(home.select_one("#ending")) == ["p/ending.html"]
    assert home.select_one("#ending .item")["data-end"] == "2026-12-06"
    assert home.select_one("#ending[hidden]") and home.select_one("#deals[hidden]")
    for key in ("ending", "deals"):
        fallback = home.select_one(f"#{key} + .deal-fallback:not([hidden])")
        assert fallback and "優惠可能已結束" in fallback.text
        assert "2026/12/04" in fallback.text and "$50" in fallback.text
    fallback = read_html(out / "p/ending.html").select_one(".deal-fallback:not([hidden])")
    assert fallback and "最後紀錄售價" in fallback.text and "$50" in fallback.text
    assert "優惠可能已結束" in fallback.text and "2026/12/04" in fallback.text
    assert read_html(out / "p/ending.html").select_one(".verdict[hidden]")
    assert read_html(out / "p/ending.html").select_one(".verdict")["data-end"] == "2026-12-06"
    assert urls(home.select_one("#deals")) == ["p/ending.html", "p/lead.html"]
    assert "p/null.html" in urls(home.select_one("#new_arrivals"))
    assert urls(home.select_one("#restocked")) == ["p/restock.html"]
    assert urls(home.select_one("#out_of_stock")) == ["p/out.html"]
    assert home.select_one("#out_of_stock h2").text == "最近缺貨"
    assert home.select_one(".lead-label").text == "有貨商品 3 天內降最多"
    assert home.select_one("#ending .shelf-heading p").text == "3 天內截止（至 12/7）"
    assert urls(home.select_one("#delisted")) == ["p/missing.html"]
    assert home.select_one("footer time")["datetime"] == "2026-12-04"

    gone = read_html(out / "p/missing.html")
    assert gone.select_one(".verdict h2").text == "商品已下架"
    assert gone.select_one(".price-block span").text == "最後紀錄售價"
    assert [row[0] for row in history(out, "missing")["rows"]] == ["2026-12-01"]
    assert read_html(out / "p/hidden.html").select_one(".price-unpublished").text == "價格未公開"
    assert history(out, "hidden")["rows"][-1][1:3] == [None, None]

    snapshot(folder, 5, *after, product("missing"), *background)
    ingest_directory(folder, db)
    assert cli_status("build-site", "--db", str(db), "--out", str(out), "--date", "2026-12-05") == 0
    assert "已下架" not in read_html(out / "p/missing.html").select_one(".online-stock").text
    assert history(out, "missing")["rows"][-1] == ["2026-12-05", 100, 100, 1]

    assert cli_status("build-site", "--db", str(db), "--out", str(out), "--date", "2026-12-04") == 0
    assert read_html(out / "p/missing.html").select_one(".verdict h2").text == "商品已下架"
    assert history(out, "drop")["rows"][-1][1] == 115


def test_drop_shelf_covers_three_days_and_shows_percent(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    background = filler(50)
    prices = {  # 12/1 到 12/5 每天的售價；首頁基準日 12/5，三天內是 12/3～12/5
        "older": [1000, 900, 900, 900, 900],      # 12/2 降價，超過三天
        "recent": [1000, 1000, 800, 800, 800],    # 12/3 降價
        "rebound": [1000, 1000, 800, 800, 1000],  # 降了又漲回去
        "today": [500, 500, 500, 500, 450],       # 今天降價
    }
    sale = product("sale", price=479, base_price=579)
    for day in range(1, 6):
        snapshot(folder, day, *(product(code, price=p[day - 1]) for code, p in prices.items()), sale, *background)
    ingest_directory(folder, db)

    assert cli_status("build-site", "--db", str(db), "--out", str(out)) == 0
    home = read_html(out / "index.html")
    assert home.select_one(".lead-label").text == "有貨商品 3 天內降最多"
    assert home.select_one(".lead-story a")["href"] == "p/recent.html"
    assert home.select_one(".lead-story .delta").text == "3 天內降 $200（20%）"
    assert home.select_one("#drops h2").text == "3 天內降價"
    assert home.select_one("#drops .shelf-heading p").text == "12/3～12/5 降價，依降價比例排列"
    assert urls(home.select_one("#drops")) == ["p/today.html"]
    assert home.select_one('#drops [href="p/today.html"] .delta').text == "3 天內降 $50（10%）"
    # 商品頁的購買建議也要有比例
    def verdict(code):
        box = read_html(out / f"p/{code}.html").select_one(".verdict")
        return box.select_one("h2").text, box.select("p")[1].text
    assert verdict("today") == ("比昨天便宜", "較前日降 $50（10%）。")
    assert verdict("recent") == ("3 天內降價", "3 天內降 $200（20%）。")
    assert verdict("sale") == ("現在買比原價省 $100（17%）", "")


def _drops_home(tmp_path, stock: dict[str, tuple[int, str | None]]):
    """每項商品前三天 1000 元，第四天降到指定售價；回傳首頁。"""
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    for day in range(1, 5):
        snapshot(folder, day, *(
            product(code, price=price if day == 4 else 1000, stock_status=status)
            for code, (price, status) in stock.items()
        ), *filler(50))
    ingest_directory(folder, db)
    site.build_site(db, out)
    return read_html(out / "index.html")


def test_home_lead_skips_products_that_cannot_be_bought(tmp_path):
    home = _drops_home(tmp_path, {
        "sold-out": (100, "outOfStock"), "unknown": (200, None), "odd": (300, "somethingNew"),
        "low": (400, "lowStock"), "plenty": (500, "inStock"),
    })
    assert home.select_one(".lead-story a")["href"] == "p/low.html"
    # 沒當主打的照降價比例留在清單，缺貨仍有標示
    assert urls(home.select_one("#drops")) == [f"p/{code}.html" for code in ("sold-out", "unknown", "odd", "plenty")]
    assert home.select_one('#drops [href="p/sold-out.html"] .stock-text').text == "線上缺貨"


def test_home_lead_explains_when_no_dropped_product_is_in_stock(tmp_path):
    home = _drops_home(tmp_path, {"sold-out": (100, "outOfStock"), "unknown": (200, None)})
    lead = home.select_one(".lead-empty")
    assert lead.select_one("h2").text == "3 天內降價的商品，目前沒有查到有貨的"
    assert lead.select_one("a")["href"] == "#drops"
    assert urls(home.select_one("#drops")) == ["p/sold-out.html", "p/unknown.html"]


def test_product_page_always_shows_percent_off_regular_price(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    for day, prices in enumerate(((900, 900), (900, 900), (900, 900), (800, 900), (800, 700)), 1):
        snapshot(folder, day, *(product(code, price=price, base_price=1000)
                                for code, price in zip(("recent", "today"), prices)), *filler(50))
    ingest_directory(folder, db)
    site.build_site(db, out)

    def explanation(code):
        return read_html(out / f"p/{code}.html").select(".verdict p")[1].text
    assert explanation("today") == "較前日降 $200（22%）。比原價省 $300（30%）。"
    assert explanation("recent") == "3 天內降 $100（11%）。比原價省 $200（20%）。"


@pytest.mark.parametrize("status", ["new", "tie"])
def test_record_low_verdict_keeps_percent_off_regular_price(status):
    item = site.SiteProduct(
        code="low", name="low", english_name=None, image=None, url=None, unit=None, pickup_only=False,
        history=[{"price": 479, "base_price": 579, "stock_status": "inStock"}], delisted=None,
        saving=100, low_status=status,
    )
    assert "比原價省 $100（17%）" in site._verdict(item, "較前日")[1]


def test_home_hides_excluded_categories_but_browse_keeps_them(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    paths = {
        "ring": ["Jewelry-Gold", "Diamond"], "bulk": ["Business-Delivery", "Hardware"],
        "watch": ["Clothing-Accessories", "Watches"],
        "shades": ["Clothing-Accessories", "Sunglasses-Eyeglasses"],
        "shoes": ["Clothing-Accessories", "Shoes"],
    }
    for day, price in ((1, 1000), (2, 500)):
        snapshot(folder, day, *(product(code, category_path=path, price=price, base_price=1000)
                                for code, path in paths.items()), *filler(50))
    ingest_directory(folder, db)
    site.build_site(db, out)
    home = read_html(out / "index.html")
    linked = {a["href"] for a in home.select('a[href^="p/"]')}
    assert linked == {"p/shoes.html"}
    assert "手錶" in home.select_one(".home-note").text
    assert home.select_one(".home-note a")["href"] == "browse.html"
    rows = {row["code"] for row in json.loads((out / "data/products.json").read_text())}
    assert set(paths) <= rows
    catalog = json.loads((out / "data/products.json").read_text())
    assert {row["code"] for row in catalog if row.get("excludeHome")} == set(paths) - {"shoes"}
    assert all((out / f"p/{code}.html").exists() for code in paths)


def test_every_page_has_full_nav_and_versioned_assets(tmp_path, monkeypatch):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    snapshot(folder, 1, product("one"))
    ingest_directory(folder, db)

    def versions():
        site.build_site(db, out)
        found = set()
        for path in out.rglob("*.html"):
            page = read_html(path)
            nav = [a.text for a in page.select('nav[aria-label="主要導覽"] a')]
            assert nav == ["找商品", "逛分類", "比價格"], path
            for value in [t["href"] for t in page.select("link")] + [t["src"] for t in page.select("script")]:
                name, _, version = value.partition("?v=")
                assert (path.parent / name).is_file() and version, value
                found.add(version)
        assert len(found) == 1
        return found

    before = versions()
    changed = tmp_path / "assets"
    shutil.copytree(site.ASSETS, changed)
    (changed / "site.js").write_text("// changed")
    monkeypatch.setattr(site, "ASSETS", changed)
    assert versions() != before


def test_each_product_adds_only_one_file(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    counts = []
    for day, size in ((1, 10), (2, 30)):
        snapshot(folder, day, *filler(size))
        ingest_directory(folder, db)
        site.build_site(db, out)
        counts.append(sum(path.is_file() for path in out.rglob("*")))
    assert counts[1] - counts[0] == 20
    assert not (out / "data/history").exists()


def test_site_asks_search_engines_not_to_index_any_page(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    snapshot(folder, 1, product("one"))
    ingest_directory(folder, db)
    site.build_site(db, out)
    assert (out / "_headers").read_text() == "/*\n  X-Robots-Tag: noindex\n"


def test_serve_forbids_browser_from_storing_files(tmp_path):
    (tmp_path / "index.html").write_text("first")
    server = site.create_server(tmp_path, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert server.server_address[0] == "127.0.0.1"
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with urlopen(url) as response:
            assert response.headers["Cache-Control"] == "no-store"
            assert response.read() == b"first"
    finally:
        server.shutdown()
        server.server_close()


def test_home_hides_excluded_products_that_lost_their_category(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    names = {"shades": "ETRO 太陽眼鏡 金色", "gold": "24K黃金戒指 200厘", "ring": "1.08克拉 鉑金戒指",
             "coffee": "黃金烘焙綜合咖啡豆", "brush": "智能鑽石刷頭 7入"}
    for day, price in ((1, 1000), (2, 500)):
        snapshot(folder, day, *(product(code, name=name, category_path=[], price=price, base_price=1000)
                                for code, name in names.items()), *filler(50))
    ingest_directory(folder, db)
    site.build_site(db, out)
    linked = {a["href"] for a in read_html(out / "index.html").select('a[href^="p/"]')}
    assert linked == {"p/coffee.html", "p/brush.html"}


def test_home_does_not_claim_no_drops_without_a_price_before_the_window(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    for day, price in ((3, 1000), (4, 800)):
        snapshot(folder, day, product("one", price=price, base_price=1000), *filler(50))
    ingest_directory(folder, db)
    site.build_site(db, out)
    home = read_html(out / "index.html")
    assert home.select_one(".lead-empty h2").text == "價格紀錄剛開始累積"
    assert home.select_one("#drops .shelf-empty").text == "還沒有 3 天前的價格可以比較"


def test_browse_excludes_products_not_yet_seen_and_marks_unknown_stock(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    food = ["Food-Dining", "Snacks"]
    first = [product("old", category_path=food), product("unknown", category_path=food, stock_status=None)]
    snapshot(folder, 1, *first)
    snapshot(folder, 2, *first, product("later", category_path=food))
    ingest_directory(folder, db)
    site.build_site(db, out, reference=date(2026, 12, 1))
    rows = {row["code"]: row for row in json.loads((out / "data/products.json").read_text())}
    assert "cat" not in rows["later"] and rows["old"]["cat"] == "Food-Dining"
    assert "status" not in rows["old"] and rows["unknown"]["status"] == "庫存未公開"
    assert json.loads((out / "data/categories.json").read_text())[0]["count"] == 2


@pytest.mark.parametrize(("amount", "base", "label"), [
    (4, 1000, "（不到 1%）"), (125, 1000, "（13%）"), (100, 579, "（17%）"),
])
def test_percent_label_rounds_half_up_and_keeps_small_discounts(amount, base, label):
    assert site._percent(amount, base) == label


def test_out_of_stock_verdict_keeps_percent_off_regular_price():
    item = site.SiteProduct(
        code="out", name="out", english_name=None, image=None, url=None, unit=None, pickup_only=False,
        history=[{"price": 479, "base_price": 589, "stock_status": "outOfStock"}], delisted=None, saving=110,
    )
    assert site._verdict(item, "較前日") == ("線上缺貨", "可以等補貨再看價格。比原價省 $110（19%）。")


def test_serve_rejects_missing_site(tmp_path, capsys):
    assert cli_status("serve", "--dir", str(tmp_path / "none")) == 1
    assert "build-site" in capsys.readouterr().err


def test_browse_page_groups_products_by_chinese_category(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    snapshot(
        folder, 1,
        product("snack", category_path=["Food-Dining", "Snacks", "Chips"], price=80, base_price=100),
        product("drink", category_path=["Food-Dining", "Drinks"], price=50, base_price=50),
        product("shoes", category_path=["Clothing-Accessories", "Shoes"]),
        product("watch", category_path=["Clothing-Accessories", "Watches"]),
        product("ring", category_path=["Jewelry-Gold", "Diamond"]),
        product("tire", category_path=["Tire", "Michelin-205-55-R16"]),
        product("brand", category_path=["3M"]),
        product("odd", category_path=["Sports-Lifestyle", "Tickets-Voucher"]),
    )
    ingest_directory(folder, db)
    assert cli_status("build-site", "--db", str(db), "--out", str(out)) == 0

    categories = json.loads((out / "data/categories.json").read_text())
    # 依商品數排序；不常逛的珠寶排在後面，「其他」固定最後
    assert [c["key"] for c in categories] == [
        "Clothing-Accessories", "Food-Dining", "Sports-Lifestyle", "Tire", "Jewelry-Gold", "other"]
    food = categories[1]
    assert (food["name"], food["count"]) == ("食品", 2)
    assert food["subs"] == [{"key": "Drinks", "name": "飲料", "count": 1}, {"key": "Snacks", "name": "零食", "count": 1}]
    assert [s["name"] for s in categories[0]["subs"]] == ["鞋", "手錶"]
    assert categories[2]["subs"] == [{"key": "other", "name": "其他", "count": 1}]
    assert categories[3]["subs"] == [] and categories[5] == {"key": "other", "name": "其他", "count": 1, "subs": []}

    rows = {row["code"]: row for row in json.loads((out / "data/products.json").read_text())}
    assert (rows["snack"]["cat"], rows["snack"]["sub"], rows["snack"]["base"]) == ("Food-Dining", "Snacks", 100)
    assert "base" not in rows["drink"]
    assert rows["tire"]["cat"] == "Tire" and "sub" not in rows["tire"]
    assert rows["brand"]["cat"] == "other"

    page = read_html(out / "browse.html")
    assert page.select_one('nav[aria-label="主要導覽"] [aria-current]').text == "逛分類"
    links = page.select("#browse-categories a")
    assert [a.text for a in links[:2]] == ["全部商品8", "服飾配件2"]
    assert links[2]["href"] == "browse.html?cat=Food-Dining"
    assert "逛分類" in [a.text for a in read_html(out / "index.html").select('nav[aria-label="主要導覽"] a')]


def test_empty_home_sections_and_product_fields(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    snapshot(folder, 1, product("0001", average_rating=None, review_count=8, price=120,
                               price_per_unit=60, unit_type="公升", warehouse_pickup_only=True))
    ingest_directory(folder, db)
    site.build_site(db, out)
    home = read_html(out / "index.html")
    for key in ("drops", "ending", "deals", "new_arrivals", "restocked", "out_of_stock", "delisted"):
        assert home.select_one(f"#{key} .shelf-empty")
    assert home.select_one(".lead-empty h2").text == "價格紀錄剛開始累積"
    assert not home.select_one("#lows")
    item = read_html(out / "p/0001.html")
    facts = item.select_one(".facts").get_text(" ", strip=True)
    assert "評分未公開" in facts and "8 則評價" in facts and "$60／公升" in facts and "僅限賣場取貨" in facts
    assert "價格紀錄剛開始累積" in item.select_one(".history-note").text


def test_site_shows_mass_delistings_only_after_events_are_published(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    catalog = filler(100)
    snapshot(folder, 1, *catalog)
    snapshot(folder, 2, *catalog[3:])
    held = snapshot(folder, 3, *catalog[3:])
    reference = date(2026, 12, 3)
    pending = ingest_directory(folder, db)
    assert held in pending.absence_warnings
    with PriceDB(db) as reader:
        assert reader.recent_events(reference, 3, "disappeared") == []

    site.build_site(db, out, images="none")
    assert urls(read_html(out / "index.html").select_one("#delisted")) == []
    product_page = out / "p/filler-000.html"
    assert "已下架" not in read_html(product_page).select_one(".online-stock").text
    index = json.loads((out / "data/products.json").read_text())
    assert "status" not in next(row for row in index if row["code"] == "filler-000")

    approved = ingest_directory(folder, db, accept_mass_absence=held)
    assert approved.accepted_absence == 3
    with PriceDB(db) as reader:
        assert [event["code"] for event in reader.recent_events(reference, 3, "disappeared")] == [
            "filler-000", "filler-001", "filler-002",
        ]
    site.build_site(db, out, images="none")
    assert urls(read_html(out / "index.html").select_one("#delisted")) == [
        "p/filler-000.html", "p/filler-001.html", "p/filler-002.html",
    ]
    assert read_html(product_page).select_one(".verdict h2").text == "商品已下架"
    index = json.loads((out / "data/products.json").read_text())
    assert next(row for row in index if row["code"] == "filler-000")["status"] == "已下架"


def test_promo_clipping_in_taipei_and_compressed_gap(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    initial = {"promo_start": "2026-11-28T00:00:00+08:00", "promo_end": "2026-12-01T14:30:00Z"}
    later = {"promo_start": "2026-12-03T04:00:00Z", "promo_end": "2027-01-19T20:00:00+08:00"}
    unchanged = product("a", price=80, **initial)
    snapshot(folder, 1, unchanged, product("b"), product("c"))
    snapshot(folder, 2, product("b"), product("c"), complete=False)
    snapshot(folder, 3, unchanged, product("b"), product("c"))
    snapshot(folder, 5, product("a", price=85, **later), product("b"), product("c"))
    ingest_directory(folder, db)
    site.build_site(db, out)
    chart = history(out, "a")
    assert chart["rows"] == [
        ["2026-12-01", 80, 100, 0], ["2026-12-03", 80, 100, 0], ["2026-12-05", 85, 100, 0],
    ]

    def ms(day, hour=0, minute=0):
        return int(datetime(2026, 12, day, hour, minute, tzinfo=TAIPEI).timestamp() * 1000)

    assert chart["promos"] == [[ms(1), ms(2)], [ms(5), ms(6)]]
    assert [r[0] for r in history(out, "b")["rows"]] == ["2026-12-01", "2026-12-03", "2026-12-05"]


def test_provable_membership_and_thirty_complete_taipei_dates(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    for day in range(1, 32):
        snapshot(folder, day, product("a", price=80 if day == 31 else 100),
                 product("b", price=80 if day in {27, 31} else 100), complete=day != 29)
    snapshot(folder, 28, product("a", price=100), product("b", price=100), hour=18)
    snapshot(folder, 31, product("a", price=80), product("b", price=80), hour=18)
    for day, price, base in [(1, 80, 100), (2, 80, 90), (3, 95, 100), (4, 80, 100), (5, 80, 100)]:
        snapshot(
            folder, day, product("a", price=price, base_price=base), product("b", price=80),
            hour=18, started_at=f"2027-01-{day:02d}T18:00:00+08:00",
        )
    # This price was superseded before the same Taipei day's last observation.
    snapshot(folder, 3, product("a", price=70), product("b", price=80),
             hour=9, started_at="2027-01-03T09:00:00+08:00")
    assert ingest_directory(folder, db).ingested == 39

    with PriceDB(db) as reader:
        calendar = reader.site_calendar()
        assert all(run["full_membership"] for run in calendar)
    site.build_site(db, out, reference=date(2026, 12, 30))
    assert "歷史新低" not in (out / "index.html").read_text()
    assert "歷史新低" not in (out / "p/a.html").read_text()
    assert len(history(out, "a")["rows"]) == 30
    for reference in [date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2)]:
        site.build_site(db, out, reference=reference)
        assert urls(read_html(out / "index.html").select_one("#lows")) == ["p/a.html"], reference
        assert read_html(out / "p/a.html").select_one(".verdict h2").text == "歷史新低"
        assert read_html(out / "p/b.html").select_one(".verdict h2").text == "追平紀錄最低價"
    site.build_site(db, out, reference=date(2027, 1, 3))
    assert urls(read_html(out / "index.html").select_one("#lows")) == []
    assert "歷史新低" not in (out / "p/a.html").read_text()
    for reference in [date(2027, 1, 4), date(2027, 1, 5)]:
        site.build_site(db, out, reference=reference)
        assert urls(read_html(out / "index.html").select_one("#lows")) == []
        assert read_html(out / "p/a.html").select_one(".verdict h2").text == "追平紀錄最低價"


def test_security_and_determinism_in_remote_and_no_images_modes(tmp_path, capsys):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    hostile = '名 <script>alert("危")</script> & " onerror=\u2028\u2029'
    snapshot(
        folder, 1,
        product("Valid-00", name=hostile, english_name=hostile, unit_type=hostile,
                category_path=[hostile], price_per_unit=10, url="javascript:alert(1)",
                image_url='https://www.costco.com.tw/p.jpg?x="evil"&a=1'),
        product("offsite", url="https://www.costco.com.tw@evil.example/", image_url="https://other.example/"),
        product("absolute", url="https://www.costco.com.tw:8443/ignored", image_url="http://www.costco.com.tw/"),
        product("link", url='https://WWW.COSTCO.COM.TW:443/p?x="quoted"&a=1',
                image_url="https://www.costco.com.tw\\@other.example/a"),
        product("valid-00"), product("../bad"), product('<script>"\u2028'),
    )
    ingest_directory(folder, db)
    assert cli_status("build-site", "--db", str(db), "--out", str(out)) == 0
    assert "略過 3 個無效或重複品號" in capsys.readouterr().err
    page = read_html(out / "p/Valid-00.html")
    assert page.select_one("h1").text == hostile
    assert hostile in page.select_one(".facts").text
    assert page.select_one("img")["alt"] == hostile
    assert page.select_one("img")["src"] == 'https://www.costco.com.tw/p.jpg?x="evil"&a=1'
    assert set(page.select_one("img").attrs) == {"src", "alt", "width", "height", "loading", "decoding", "referrerpolicy"}
    assert page.select_one("img")["referrerpolicy"] == "no-referrer"
    assert not page.select_one("a.official-link")
    assert all(tag.get("src") for tag in page.select("script"))
    assert not any(tag.attrs.get("onerror") for tag in page.find_all(True))
    for code in ("offsite", "absolute"):
        bad = read_html(out / "p" / (code + ".html"))
        assert not bad.select_one("a.official-link, img")
    official = read_html(out / "p/link.html").select_one("a.official-link")
    assert official["href"] == 'https://www.costco.com.tw/p?x="quoted"&a=1'
    assert set(official["rel"]) == {"noopener", "noreferrer"}
    data = (out / "data/products.json").read_text()
    assert "<" not in data and ">" not in data and "&" not in data and "\u2028" not in data and "\u2029" not in data
    assert r"\u2028" in data and json.loads(data)[0]["name"] == hostile
    assert len(list((out / "p").glob("*.html"))) == 4

    for file in (out / "index.html", out / "compare.html", out / "p/Valid-00.html"):
        policy = read_html(file).select_one('meta[http-equiv="Content-Security-Policy"]')["content"]
        assert policy == (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self' https://www.costco.com.tw; base-uri 'none'; object-src 'none'; form-action 'self'"
        )

    def generated():
        return {file.relative_to(out): file.read_bytes() for file in out.rglob("*") if file.is_file()}

    first = generated()
    site.build_site(db, out)
    assert generated() == first
    site.build_site(db, out, images="none")
    page = read_html(out / "p/Valid-00.html")
    assert not page.select_one("img")
    assert page.select_one(".image-fallback").text.strip() == "暫無照片"
    for file in (out / "index.html", out / "compare.html", out / "p/Valid-00.html"):
        policy = read_html(file).select_one('meta[http-equiv="Content-Security-Policy"]')["content"]
        assert policy == (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self'; base-uri 'none'; object-src 'none'; form-action 'self'"
        )
    assert all("image" not in row for row in json.loads((out / "data/products.json").read_text()))


def test_failed_build_leaves_previous_site_intact(tmp_path, monkeypatch, capsys):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    snapshot(folder, 1, product("sku"))
    ingest_directory(folder, db)
    site.build_site(db, out)
    before = {path.relative_to(out): path.read_bytes() for path in out.rglob("*") if path.is_file()}

    def fail(staged_json, _):
        assert staged_json.is_relative_to(out.parent) and not staged_json.is_relative_to(out)
        raise OSError("模擬寫入失敗")

    monkeypatch.setattr(site, "_write_json", fail)
    assert cli_status("build-site", "--db", str(db), "--out", str(out)) == 1
    assert "網站建立失敗" in capsys.readouterr().err
    assert before == {path.relative_to(out): path.read_bytes() for path in out.rglob("*") if path.is_file()}
    assert not list(tmp_path.glob(".site.build-*"))

    assert cli_status("build-site", "--db", str(db), "--out", str(out), "--date", "20261201") == 1
    assert cli_status("build-site", "--db", str(db), "--out", str(out), "--images", "bad") == 1


def test_only_empty_or_marked_output_may_be_replaced(tmp_path, capsys):
    folder, db = tmp_path / "input", tmp_path / "prices.db"
    snapshot(folder, 1, product("sku"))
    ingest_directory(folder, db)
    out = tmp_path / "Documents"
    important = out / "important" / "thesis.txt"
    important.parent.mkdir(parents=True)
    important.write_text("preserve this")
    assert cli_status("build-site", "--db", str(db), "--out", str(out)) == 1
    assert important.read_text() == "preserve this"
    assert ".costco-site" in capsys.readouterr().err

    output = tmp_path / "site"
    output.mkdir()
    site.build_site(db, output)
    marker = output / ".costco-site"
    assert marker.is_file() and not marker.is_symlink()
    site.build_site(db, output, images="none")
    assert marker.is_file()
    marker.unlink()
    marker.symlink_to(important)
    assert cli_status("build-site", "--db", str(db), "--out", str(output)) == 1
    assert important.read_text() == "preserve this"


@pytest.mark.parametrize("protected, parent", [
    ("snapshots", False), ("snapshots", True), ("database", False), ("database", True),
    ("repository", False), ("repository", True), ("home", False), ("home", True),
])
def test_even_marked_outputs_must_not_contain_protected_directories(tmp_path, monkeypatch, protected, parent):
    db = tmp_path / "readable" / "prices.db"
    folder = tmp_path / "input"
    snapshot(folder, 1, product("sku"))
    ingest_directory(folder, db)
    project = tmp_path / "project" / "repo"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    (project / ".git").write_text("gitdir: /unused\n")
    home = tmp_path / "Users" / "buyer"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    db_directory = tmp_path / "data-root" / "dbs"
    db_directory.mkdir(parents=True)
    alias = db_directory / "data.db"
    alias.symlink_to(db)
    destinations = {
        "snapshots": project / "data" / "snapshots", "database": db_directory,
        "repository": project, "home": home,
    }
    target = destinations[protected]
    target.mkdir(parents=True, exist_ok=True)
    out = target.parent if parent else target
    (out / ".costco-site").write_text("")
    sentinel = target / "preserve.txt"
    sentinel.write_text("preserve this")
    assert cli_status("build-site", "--db", str(alias), "--out", str(out)) == 1
    assert sentinel.read_text() == "preserve this"


def test_build_prunes_only_old_matching_staging_directories(tmp_path):
    folder, db, out = tmp_path / "input", tmp_path / "prices.db", tmp_path / "site"
    snapshot(folder, 1, product("sku"))
    ingest_directory(folder, db)
    older = time.time() - 3700
    for name in [".site.build-old", ".site.build-live", ".site.build-", ".other.build-old"]:
        stage = tmp_path / name
        stage.mkdir()
        (stage / "file").write_text("marker")
        if name != ".site.build-live":
            os.utime(stage, (older, older))
    file = tmp_path / ".site.build-file"
    file.write_text("preserve")
    os.utime(file, (older, older))
    link = tmp_path / ".site.build-link"
    link.symlink_to(folder, target_is_directory=True)
    os.utime(link, (older, older), follow_symlinks=False)

    site.build_site(db, out)
    assert not (tmp_path / ".site.build-old").exists()
    for name in [".site.build-live", ".site.build-", ".other.build-old"]:
        assert (tmp_path / name / "file").exists()
    assert file.is_file() and link.is_symlink() and folder.is_dir()


def test_promotion_bands_require_last_observed_visible_discount(tmp_path):
    folder, db, out = tmp_path / "input", tmp_path / "prices.db", tmp_path / "site"
    promo = {"promo_start": "2026-12-01T17:00:00+08:00", "promo_end": "2026-12-06T10:00:00+08:00"}
    for day in [1, 2, 4, 5, 6]:
        snapshot(folder, day, product("sku", price=50 if day != 4 else 100,
                                       hide_price=day == 5, **promo))
    snapshot(folder, 6, product("sku", price=100, **promo), hour=18)
    ingest_directory(folder, db)
    site.build_site(db, out)
    ms = lambda day: int(datetime(2026, 12, day, tzinfo=TAIPEI).timestamp() * 1000)
    assert history(out, "sku")["promos"] == [[ms(1), ms(3)]]


def test_recent_stock_and_delisting_shelves_are_capped(tmp_path):
    folder, db, out = tmp_path / "input", tmp_path / "prices.db", tmp_path / "site"
    backgrounds = filler(110)
    old_stock = product("old-stock")
    ancient = product("old-delisted")
    recent = product("recent-delisted")
    recovered = product("recovered")
    offers = [product(f"offer-{i:03}", price=80) for i in range(65)]
    changed = [product(f"out-{i:03}") for i in range(62)]
    stable = product("baseline", stock_status="outOfStock")
    snapshot(folder, 1, old_stock, ancient, recent, recovered, stable, *changed, *offers, *backgrounds)
    old_stock = product("old-stock", stock_status="outOfStock")
    snapshot(folder, 2, old_stock, recent, recovered, stable, *changed, *offers, *backgrounds)
    snapshot(folder, 3, old_stock, recent, recovered, stable, *changed, *offers, *backgrounds)
    changed = [row | {"stock_status": "outOfStock"} for row in changed]
    snapshot(folder, 4, old_stock, recent, recovered | {"stock_status": "outOfStock"}, stable,
             *changed, *offers, *backgrounds)
    snapshot(folder, 7, old_stock, recovered, stable, *changed, *offers, *backgrounds)
    snapshot(folder, 10, old_stock, recovered, stable, *changed, *offers, *backgrounds)
    ingest_directory(folder, db)
    site.build_site(db, out)
    home = read_html(out / "index.html")
    recent_stock = home.select_one("#out_of_stock")
    assert urls(recent_stock) == [f"p/out-{i:03}.html" for i in range(60)]
    assert recent_stock.select_one("a[href='#search']").text == "搜尋其餘 2 項"
    assert len(urls(home.select_one("#deals"))) == 60
    assert home.select_one("#deals a[href='#search']").text == "搜尋其餘 5 項"
    assert urls(home.select_one("#delisted")) == ["p/recent-delisted.html"]
    assert read_html(out / "p/old-delisted.html").select_one(".verdict h2").text == "商品已下架"


@pytest.mark.parametrize("url", [
    r"https://evil.example\@www.costco.com.tw/", "https://u@www.costco.com.tw/",
])
def test_costco_urls_reject_backslashes_and_userinfo(url):
    assert site._costco_url(url) is None


def test_browser_assets_prohibit_html_insertion_and_word_equal_price_clearly():
    unsafe_api = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b|\bdocument\s*\.\s*write(?:ln)?\b")
    assets = list(site.ASSETS.glob("*.js"))
    assert assets
    for path in assets:
        assert not unsafe_api.search(path.read_text()), path.name
    assert "售價＝原價 $" in (site.ASSETS / "chart.js").read_text()


def test_home_assets_have_compact_fallback_for_missing_lead_and_deal_images():
    style = (site.ASSETS / "style.css").read_text()
    assert ".lead-story:has(.photo.missing)" in style
    assert re.search(r"\.a-grid\s+\.photo\.missing\s*\{[^}]*aspect-ratio:\s*auto", style)


def test_cleanup_preserves_stale_directory_containing_input_database(tmp_path):
    folder, stage = tmp_path / "input", tmp_path / ".site.build-old"
    db, out = stage / "prices.db", tmp_path / "site"
    snapshot(folder, 1, product("sku"))
    ingest_directory(folder, db)
    older = time.time() - 3700
    os.utime(stage, (older, older))

    site.build_site(db, out)

    assert db.is_file()
    assert (out / "p/sku.html").is_file()


def test_database_adjacent_snapshot_directory_is_protected(tmp_path, capsys):
    folder, db = tmp_path / "custom-data" / "snapshots", tmp_path / "custom-data" / "prices.db"
    run_id = snapshot(folder, 1, product("sku"))
    ingest_directory(folder, db)
    (folder / ".costco-site").write_text("")
    assert cli_status("build-site", "--db", str(db), "--out", str(folder)) == 1
    assert "快照目錄" in capsys.readouterr().err
    assert (folder / f"{run_id}.jsonl.gz").is_file()
