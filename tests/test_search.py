"""用 Node 直接執行網站的 search.js，測試搜尋比對與排序。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unicodedata

import pytest

from costco_tracker import site

ROWS = [
    {"code": "100001", "name": "科克蘭 三層抽取衛生紙 120張 X 24入", "english": "Kirkland Signature Bath Tissue"},
    {"code": "100002", "name": "舒潔 三層抽取式衛生紙 120抽 X 64入", "english": "Kleenex Bath Tissue"},
    {"code": "100003", "name": "科克蘭濕式衛生紙 64張 X 10包", "english": "Kirkland Signature Moist Wipes"},
    {"code": "100004", "name": "科克蘭 冷凍蝦仁 908公克", "english": "Kirkland Signature Shrimp"},
    {"code": "100005", "name": "Apple Watch Series 12 智慧手錶", "english": "Apple Watch Series 12"},
    {"code": "100006", "name": "3M 隨手黏 除塵滾筒", "english": "3M Lint Roller"},
    {"code": "100007", "name": "熱銷組合 衛生紙", "english": "Bundle 100001 Refill"},
    {"code": "100008", "name": "衛生紙", "english": "Tissue"},
    {"code": "A-200", "name": "商品 5 0 款", "english": "Plain V Item"},
]


def run_node(asset: str, expression: str, data: object = None):
    """載入網站的 JavaScript 檔，回傳運算式的結果；運算式可以用 data。"""
    node = shutil.which("node")
    if not node:
        if os.environ.get("CI"):
            pytest.fail("CI 必須有 Node 才能測試網站的 JavaScript。")
        pytest.skip("沒有安裝 Node")
    script = f"""
      const fs = require('fs');
      globalThis.window = globalThis;
      (0, eval)(fs.readFileSync(process.argv[1], 'utf8'));
      const data = JSON.parse(fs.readFileSync(0, 'utf8'));
      console.log(JSON.stringify({expression}));
    """
    result = subprocess.run(
        [node, "-e", script, str(site.ASSETS / asset)],
        input=json.dumps(data), capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(result.stdout)


def search(*queries: str, rows=ROWS) -> list[list[str]]:
    return run_node("search.js", """(() => {
      const prepared = data.rows.map(ProductSearch.prepare);
      return data.queries.map((q) => ProductSearch.find(prepared, q).map((p) => p.code));
    })()""", {"rows": rows, "queries": queries})


def test_chinese_words_match_with_or_without_spaces():
    joined, spaced, swapped = search("科克蘭衛生紙", "科克蘭 衛生紙", "衛生紙科克蘭")
    assert set(joined) == set(spaced) == set(swapped) == {"100001", "100003"}


def test_every_part_of_a_joined_query_must_match():
    # 「蝦仁」和「舒潔」不在同一項商品；三個字的詞不會被拆成單字亂找
    assert search("舒潔蝦仁", "衛生棉", "科克蘭鮭魚") == [[], [], []]


def test_code_english_and_full_width_queries_still_work():
    wide = "ＫＩＲＫＬＡＮＤ　ｓｈｒｉｍｐ"
    assert unicodedata.normalize("NFKC", wide) == "KIRKLAND shrimp"
    assert search("100004", "kirkland shrimp", wide, "a-200", "３Ｍ") == [
        ["100004"], ["100004"], ["100004"], ["A-200"], ["100006"]]


def test_mixed_latin_and_chinese_without_spaces():
    assert search("3M除塵滾筒", "kirkland衛生紙", "applewatch") == [["100006"], ["100001", "100003"], ["100005"]]


def test_removing_spaces_does_not_invent_numbers_or_short_latin_words():
    # 「5 0」不是 50，「Plain V」不是 nv
    assert search("50", "nv") == [[], []]
    rows = [{"code": "1", "name": "商品 5 0 款"}, {"code": "2", "name": "Sealed 燈罩"}]
    assert search("50款", "商品50", "led燈", rows=rows) == [[], [], []]


def test_english_names_and_punctuation():
    assert search("bathtissue", "科克蘭、衛生紙", "科克蘭，衛生紙", "、") == [
        ["100001", "100002"], ["100001", "100003"], ["100001", "100003"], []]
    assert search("1,000張", rows=[{"code": "1", "name": "濾紙 1,000張"}]) == [["1"]]


def test_exact_matches_come_first():
    assert search("100001") == [["100001", "100007"]]
    # 品名完全相同最前面，其餘維持目錄順序
    assert search("衛生紙") == [["100008", "100001", "100002", "100003", "100007"]]
    # 品名直接含有整個搜尋詞的，排在拆開才符合的前面
    assert search("科克蘭濕式") == [["100003"]]
    rows = [{"code": "1", "name": "無糖 黃豆 豆漿"}, {"code": "2", "name": "有機無糖豆漿"}, {"code": "3", "name": "無糖 豆漿"}]
    # 只差空格也算品名相同；英文品名相同也排最前面
    assert search("無糖豆漿", rows=rows) == [["3", "2", "1"]]
    assert search("tissue")[0][0] == "100008"


def test_latin_words_prefer_whole_words():
    rows = [{"code": "1", "name": "KTV 圖卡"}, {"code": "2", "name": "Google TV 顯示器"},
            {"code": "3", "name": "燈罩", "english": "Sealed Lamp"}, {"code": "4", "name": "吸頂燈 LED"}]
    # 原本找得到的不會消失，只是排後面；拆開比對時不拿英文單字的一部分湊數
    assert search("tv", "led燈", rows=rows) == [["2", "1"], ["4"]]


def test_very_long_query_finishes_quickly():
    [found] = search("衛生紙" * 2000, rows=ROWS * 1000)
    assert len(found) == 5000
