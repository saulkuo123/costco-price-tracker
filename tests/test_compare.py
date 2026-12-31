"""單價重算，以及網站 compare.js 的比較清單與單價比較。"""

from __future__ import annotations

import json

import pytest

from costco_tracker import site
from costco_tracker.pricedb import ingest_directory
from test_build_site import read_html
from test_pricedb import filler, product, snapshot
from test_search import run_node


@pytest.mark.parametrize(("name", "price", "source", "unit", "expected"), [
    # 好市多標 $0.15：1,100 ÷（120×64）＝0.1432，被無條件進位到分
    ("舒潔 三層抽取式衛生紙 120抽 X 64入", 1100, 0.15, "張", 1100 / 7680),
    ("舒潔 三層抽取式衛生紙 120抽 X 64入", 1439, 0.19, "張", 1439 / 7680),
    ("蓓比適 迷你濕式衛生紙 10張 X 3入 X 15包", 479, 1.07, "張", 479 / 450),
    ("中衛 酒精棉片 800片 (200片 X 4盒)", 425, 0.54, "片", 425 / 800),
    ("Vital Proteins 膠原蛋白粉 680公克", 929, 1.37, "公克", 929 / 680),
    ("科克蘭 有機咖啡豆 1.36公斤", 849, 62.43, "100公克", 849 / 13.6),
    ("五月花 摺疊擦手紙 200抽 X 20包", 629, 31.45, "包", 629 / 20),
    ("某牌濾紙 1,000張", 789, 0.79, "張", 0.789),
])
def test_unit_price_is_recalculated_when_the_name_confirms_the_quantity(name, price, source, unit, expected):
    found = site._unit_price(name, price, source, unit)
    assert found.own and not found.odd
    assert found.value == pytest.approx(expected)


@pytest.mark.parametrize(("name", "source", "unit"), [
    ("沒有寫數量的衛生紙", 0.15, "張"),
    ("安安 看護墊 6+2片 X 12包", 10.41, "片"),    # 品名的數量不能直接相乘
    ("淡紋眼霜 30毫升+7毫升", 27.03, "毫升"),       # 組合包，品名的數量不完整
    ("試用包 100張 X 500入", 0.02, "張"),          #進位後太粗，對得上也不能當證明
    ("科克蘭 機油 946毫升 X 6入", 176.9, "公升"),  # 跟品名差一點點，來源用的數量不同
])
def test_unit_price_keeps_the_source_value_without_a_reliable_quantity(name, source, unit):
    found = site._unit_price(name, 1000, source, unit)
    assert (found.value, found.own, found.odd) == (source, False, False)


@pytest.mark.parametrize(("name", "price", "source", "unit"), [
    ("洗髮精 1000毫升+200毫升", 360, 0.36, "毫升"),        # 其中一段碰巧吻合，但總量是 1200
    ("某牌衛生紙 100抽 X 72入", 1100, 0.15, "張"),         # 0.1528 無條件進位是 0.16，不是 0.15
    ("組合 100張 大包 50張", 100, 1.0, "張"),              # 兩個數量不一樣，不知道該用哪個
    ("冷凍蝦仁 2磅 / 908公克 X 8包", 3000, 187.5, "磅"),    # X 8包沒有接在「2磅」後面，總量不完整
    ("即食飯 8包 X 500公克", 800, 0.2, "公克"),            # 包數寫在前面
    ("洗髮乳 400毫升 2入", 1089, 136.13, "100毫升"),       # 入數沒有寫 X
    ("鮮奶 2 X 1.89公升", 289, 76.46, "公升"),             # 倍數寫在前面
    ("香皂 100公克 16塊", 320, 20.0, "100公克"),           # 沒列出的量詞
    ("洗髮精 500毫升 潤髮乳 500毫升", 400, 40.0, "100毫升"),  # 兩瓶一樣大，總量是兩倍
    ("某水果 2 - 3公斤", 500, 200.0, "公斤"),              # 重量是範圍
])
def test_unit_price_does_not_judge_when_the_total_is_unclear(name, price, source, unit):
    found = site._unit_price(name, price, source, unit)
    assert (found.value, found.own, found.odd) == (source, False, False)


def test_unit_price_flags_a_source_value_that_contradicts_the_name():
    # 來源寫每公克 $4，但品名是 500公克 X 2包，實際約 $0.8
    found = site._unit_price("有機貝比生菜 500公克 X 2包入", 799, 4.0, "公克")
    assert (found.value, found.own, found.odd) == (4.0, False, True)


def test_unit_price_is_missing_without_price_value_or_unit():
    assert site._unit_price("某商品 10張", None, 1.0, "張") is None
    assert site._unit_price("某商品 10張", 10, None, "張") is None
    assert site._unit_price("某商品 10張", 10, 1.0, None) is None


def test_site_publishes_unit_prices_on_product_and_compare_data(tmp_path):
    folder, db, out = tmp_path / "snapshots", tmp_path / "prices.db", tmp_path / "site"
    snapshot(
        folder, 1,
        product("tissue", name="衛生紙 120抽 X 64入", price=1100, price_per_unit=0.15, unit_type="張"),
        product("powder", name="蛋白粉 大罐", price=929, price_per_unit=1.37, unit_type="公克"),
        product("odd", name="生菜 500公克 X 2包入", price=799, price_per_unit=4.0, unit_type="公克"),
        product("none"), *filler(5),
    )
    ingest_directory(folder, db)
    site.build_site(db, out)

    def unit_fact(code):
        return read_html(out / f"p/{code}.html").select(".facts dd")[1].get_text("", strip=True)
    assert unit_fact("tissue") == "$0.143／張（本站計算）"
    assert unit_fact("powder") == "$1.37／公克（好市多標示）"
    assert unit_fact("odd") == "$4／公克（好市多標示，和品名的數量對不上）"
    assert unit_fact("none") == "未公開"

    rows = {row["code"]: row for row in json.loads((out / "data/products.json").read_text())}
    assert rows["tissue"]["unit"] == {"per": "張", "value": pytest.approx(1100 / 7680, abs=1e-5)}
    # 公克換成每 100 公克才能跟其他重量單位比；slack 是好市多進位造成的誤差
    assert rows["powder"]["unit"] == {"per": "100公克", "value": 137, "slack": 1}
    assert rows["odd"]["unit"] == {"per": "100公克", "value": 400, "slack": 1, "odd": True}
    assert "unit" not in rows["none"]

    link = read_html(out / "p/tissue.html").select_one("a.compare-add")
    assert link["href"] == "../compare.html?ids=tissue" and link["data-code"] == "tissue"


def compare(expression: str, data: object = None):
    return run_node("compare.js", expression, data)


def unit(code, per, value, **extra):
    status = extra.pop("status", None)
    return {"code": code, "status": status, "unit": {"per": per, "value": value, **extra}}


def summary(*items):
    return compare("(() => { const r = CompareTools.unitSummary(data); return [r.best, r.message]; })()", list(items))


def test_lowest_unit_price_is_marked_within_the_same_unit():
    best, message = summary(unit("a", "張", 0.143), unit("b", "張", 0.126), unit("c", "張", 0.2, slack=0.01))
    assert best == ["b"] and message == ""


def test_expired_price_is_excluded_but_counts_as_a_selection():
    expired = unit("old", "100公克", 5.1) | {"expired": True}
    current = unit("current", "100公克", 5.2)
    assert summary(expired, current) == [[], "能比較單價的商品不到兩項。"]
    assert summary(expired, current, unit("other", "100公克", 8)) == [["current"], ""]


def test_different_units_are_never_compared():
    best, message = summary(unit("a", "張", 0.143), unit("b", "100公克", 0.1), unit("c", "包", 30))
    assert best == []
    assert "單位不同（張、100公克、包）" in message and "無法比較" in message
    best, message = summary(unit("a", "張", 0.143), unit("b", "張", 0.126), unit("c", "包", 0.01))
    assert best == ["b"] and "只在相同單位之間標出最低" in message


def test_rounding_ties_and_unusable_unit_prices():
    # 來源標 0.15 代表 0.14～0.15，跟算出來的 0.143 分不出高低
    best, message = summary(unit("a", "張", 0.143), unit("b", "張", 0.15, slack=0.01))
    assert best == [] and "太接近" in message
    # 進位後不同就能分高低；算出來完全相同則並列
    assert summary(unit("a", "張", 0.15, slack=0.01), unit("b", "張", 0.14, slack=0.01))[0] == ["b"]
    assert summary(unit("a", "張", 0.5), unit("b", "張", 0.5), unit("c", "張", 0.6))[0] == ["a", "b"]
    # 畫面上看起來一樣的金額不能只標其中一個
    assert summary(unit("a", "100公克", 72.551), unit("b", "100公克", 72.553))[0] == ["a", "b"]
    assert summary(unit("a", "100毫升", 1.831), unit("b", "100毫升", 1.834))[0] == ["a"]
    # 對不上品名、已下架、沒有單價的都不能當最低
    best, message = summary(
        unit("odd", "張", 0.01, odd=True), unit("gone", "張", 0.02, status="已下架"),
        {"code": "none"}, unit("ok", "張", 0.3))
    assert best == [] and "不到兩項" in message


def test_same_container_unit_reminds_that_sizes_can_differ():
    best, message = summary(unit("a", "包", 30), unit("b", "包", 20))
    assert best == ["b"] and "每包的內容量可能不同" in message


STORAGE = """
  const memory = (initial) => { const m = new Map(initial); return {
    getItem: (k) => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };
"""


def test_list_survives_and_cleans_up_bad_saved_data():
    assert compare("(() => {" + STORAGE + """
      const storage = memory(); const list = CompareTools.savedList(() => storage);
      const before = list.read(); const ok = list.write(['1', '2']);
      const again = CompareTools.savedList(() => storage).read();
      const broken = [ 'not json', '{"a":1}', '["../x", 5, "1", "1", "2", "3", "4", "5"]' ].map((text) => {
        const s = memory([['costco-compare', text]]); return CompareTools.savedList(() => s).read(); });
      return [before, ok, again, broken];
    })()""") == [[], True, ["1", "2"], [[], [], ["1", "2", "3", "4"]]]


def test_blocked_storage_is_reported_instead_of_throwing():
    assert compare("""(() => {
      const denied = CompareTools.savedList(() => { throw new Error('SecurityError'); });
      const full = CompareTools.savedList(() => ({ getItem: () => null, removeItem() {}, setItem() { throw new Error('Quota'); } }));
      const missing = CompareTools.savedList(() => null);
      return [denied, full, missing].map((list) => [list.read(), list.write(['1'])]);
    })()""") == [[None, False]] * 3
