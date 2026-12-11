from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime
from pathlib import Path

import pytest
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
    assert home.select_one(".lead-story a")["href"] == "p/lead.html"
    assert home.select_one(".lead-story .delta").text == "較前次紀錄（2026/12/02）降 $300"
    assert urls(home.select_one("#drops")) == ["p/ending.html", "p/drop.html"]
    assert "$5" in home.select_one('#drops [href="p/drop.html"] .delta').text
    assert urls(home.select_one("#ending")) == ["p/ending.html"]
    assert urls(home.select_one("#deals")) == ["p/ending.html", "p/lead.html"]
    assert "p/null.html" in urls(home.select_one("#new_arrivals"))
    assert urls(home.select_one("#restocked")) == ["p/restock.html"]
    assert urls(home.select_one("#out_of_stock")) == ["p/out.html"]
    assert home.select_one("#out_of_stock h2").text == "最近缺貨"
    assert home.select_one(".lead-label").text == "今日降最多"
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
