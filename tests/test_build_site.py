from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from bs4 import BeautifulSoup

from costco_tracker import site
from costco_tracker.pricedb import PriceDB, TAIPEI, ingest_directory
from test_pricedb import cli_status, filler, product, snapshot


def read_html(path: Path):
    return BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")


def history(out: Path, code: str):
    return json.loads((out / "data" / "history" / f"{code}.json").read_text())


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
        product("ending", **promo),
        product("flat", discount_amount=300, **promo),
        product("hidden", hide_price=True, price=25, **promo),
    ]
    snapshot(folder, 1, *before, *background)
    snapshot(folder, 2, *before[0:3], *before[4:], *background)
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
    assert home.select_one(".lead-story a")["href"] == "p/lead.html"
    assert home.select_one(".lead-story .delta").text == "較前次紀錄（2026/12/02）降 $300"
    assert urls(home.select_one("#drops")) == ["p/ending.html", "p/drop.html"]
    assert "$5" in home.select_one('#drops [href="p/drop.html"] .delta').text
    assert urls(home.select_one("#ending")) == ["p/ending.html"]
    assert urls(home.select_one("#deals")) == ["p/ending.html", "p/lead.html"]
    assert "p/out.html" in urls(home.select_one("#new_arrivals"))
    assert urls(home.select_one("#restocked")) == ["p/restock.html"]
    assert urls(home.select_one("#out_of_stock")) == ["p/out.html"]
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

    assert chart["promos"] == [[ms(1), ms(1, 22, 30)], [ms(3, 12), ms(6) - 1]]
    assert [r[0] for r in history(out, "b")["rows"]] == ["2026-12-01", "2026-12-03", "2026-12-05"]


def test_provable_membership_and_thirty_complete_taipei_dates(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    for day in range(1, 32):
        snapshot(folder, day, product("a", price=100 if day < 29 else 80), complete=day != 29)
    snapshot(folder, 28, product("a", price=100), hour=18)
    assert ingest_directory(folder, db).ingested == 32

    with PriceDB(db) as reader:
        calendar = reader.site_calendar()
        assert all(run["full_membership"] for run in calendar)
    site.build_site(db, out, reference=date(2026, 12, 30))
    assert "歷史新低" not in (out / "index.html").read_text()
    assert "歷史新低" not in (out / "p/a.html").read_text()
    assert len(history(out, "a")["rows"]) == 30
    site.build_site(db, out)
    assert urls(read_html(out / "index.html").select_one("#lows")) == ["p/a.html"]
    assert read_html(out / "p/a.html").select_one(".verdict h2").text == "歷史新低"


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
    assert official["href"] == 'https://WWW.COSTCO.COM.TW:443/p?x="quoted"&a=1'
    assert set(official["rel"]) == {"noopener", "noreferrer"}
    data = (out / "data/products.json").read_text()
    assert "<" not in data and ">" not in data and "&" not in data and "\u2028" not in data and "\u2029" not in data
    assert r"\u2028" in data and json.loads(data)[0]["name"] == hostile
    assert len(list((out / "p").glob("*.html"))) == 4

    for file in (out / "index.html", out / "compare.html", out / "p/Valid-00.html"):
        policy = read_html(file).select_one('meta[http-equiv="Content-Security-Policy"]')["content"]
        assert "script-src 'self'" in policy and "style-src 'self'" in policy
        assert "img-src 'self' https://www.costco.com.tw" in policy

    def generated():
        return {file.relative_to(out): file.read_bytes() for file in out.rglob("*") if file.is_file()}

    first = generated()
    site.build_site(db, out)
    assert generated() == first
    site.build_site(db, out, images="none")
    page = read_html(out / "p/Valid-00.html")
    assert not page.select_one("img")
    assert page.select_one(".image-fallback").text.strip() == "暫無照片"
    policy = page.select_one('meta[http-equiv="Content-Security-Policy"]')["content"]
    assert "img-src 'self';" in policy and "https://www.costco.com.tw" not in policy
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
