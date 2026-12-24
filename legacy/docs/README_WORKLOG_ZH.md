# Costco Taiwan Price Tracker

台灣 Costco 公開資料追蹤專案（履歷可用完整版本）。

## 已完成功能（你要求的 12 項）

1. 降價排行榜（`drops`）
2. 新品追蹤 7/14/30 天（`new-tracker`）
3. 缺貨/補貨事件追蹤（`stock-events`）
4. 食品價格指數（`price-index --segment food`）
5. 電子價格監控（`electronics-monitor`）
6. 品牌看板（`brand-dashboard`）
7. 關鍵字訂閱（`subscribe add/list/remove/...`）
8. 進階通知條件（`compare --min-drop-* --notify`）
9. 每日摘要通知（排程內建，預設 08:00）
10. 資料品質檢查（`quality-check`）
11. 自動擴分類（`expand-categories`）
12. 本機 Dashboard（`dashboard`）

## 追加功能（再新增 5 項）

13. 分類洞察分析（`category-insights`）
14. 通知預覽（不發送）（`alert-preview`）
15. Raw payload 健檢（`raw-audit`）
16. 週報自動生成（`weekly-brief`）
17. 關鍵字 watchlist 建議（`suggest-watchlist`）

## 新一批 10 項功能（台灣 Costco 專用）

18. 歷史最低價偵測/破底提醒（`historical-low`）
19. 單位價格解析（每 100g / 每 L / 每件）（`unit-price`）
20. 優惠期間抽取與倒數（`promo-window`）
21. 通知冷卻與去重（`alert-cooldown` + 內建 cooldown）
22. 價格趨勢預估（7/14 天）（`price-forecast`）
23. 類別季節性分析（`category-seasonality`）
24. 關鍵字命中與報酬排行（`keyword-performance`）
25. API 欄位漂移告警（`schema-drift-guard`）
26. 漏抓日期補抓（`backfill`）
27. 互動式儀表板升級（`dashboard-v2`）

## 快速開始

```bash
cd /Users/guoyaoshuo/Desktop/codex/costco-price-tracker
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## 核心操作

### 1) 批次抓取（食品/電子）

```bash
costco-tracker --db data/costco.db crawl-config \
  --config config/targets.food-electronics.json \
  --max-pages 1 \
  --save-raw-dir raw
```

### 2) 匯出 CSV / JSON（可排序）

```bash
costco-tracker --db data/costco.db export --csv exports/latest.csv --order-by price --desc
costco-tracker --db data/costco.db export-json --json exports/latest.json --order-by fetched_at --desc
```

說明：
- 會顯示 `(rows=N)`。
- 若 `rows=0`，CLI 會提示先執行 `crawl` / `crawl-config`。

### 3) 降價排行榜

```bash
costco-tracker --db data/costco.db drops --limit 20 --min-drop-pct 5 --min-drop-amount 50
```

### 4) 新品追蹤

```bash
costco-tracker --db data/costco.db new-tracker --days 30 --limit 50
```

### 5) 缺貨 / 補貨

```bash
costco-tracker --db data/costco.db stock-events --days 7
costco-tracker --db data/costco.db stock-events --days 7 --type out_of_stock
```

### 6) 食品/電子價格指數

```bash
costco-tracker --db data/costco.db price-index --segment food --days 30
costco-tracker --db data/costco.db price-index --segment electronics --days 30
```

### 7) 電子波動監控

```bash
costco-tracker --db data/costco.db electronics-monitor --days 30 --limit 20
```

### 8) 品牌看板

```bash
costco-tracker --db data/costco.db brand-dashboard --limit 20
```

### 9) 關鍵字訂閱

```bash
costco-tracker --db data/costco.db subscribe add --keyword 咖啡 --min-drop-pct 5
costco-tracker --db data/costco.db subscribe list
costco-tracker --db data/costco.db subscribe disable --target 咖啡
```

### 10) 進階通知與報表

```bash
costco-tracker --db data/costco.db compare \
  --notify \
  --min-drop-pct 5 \
  --min-drop-amount 30 \
  --report-json reports/daily.json \
  --report-md reports/daily.md
```

### 11) 資料品質檢查

```bash
costco-tracker --db data/costco.db quality-check
```

### 12) 自動擴分類（食品/電子）

```bash
costco-tracker --db data/costco.db expand-categories \
  --config config/targets.food-electronics.json \
  --tag food \
  --limit 5
```

### 13) 本機 Dashboard

```bash
costco-tracker --db data/costco.db dashboard --output dashboard/index.html
```

### 14) 每日排程（預設台灣早上 08:00）

```bash
costco-tracker --db data/costco.db schedule \
  --config config/targets.food-electronics.json \
  --time 08:00 \
  --save-raw-dir raw \
  --report-dir reports \
  --min-drop-pct 5 \
  --min-drop-amount 30
```

單次驗證（不常駐）：

```bash
costco-tracker --db data/costco.db schedule \
  --config config/targets.food-electronics.json \
  --run-once
```

等到台灣早上 08:00 跑一次後自動結束：

```bash
costco-tracker --db data/costco.db schedule \
  --config config/targets.food-electronics.json \
  --time 08:00 \
  --until-next-run
```

### 15) 分類洞察分析（食品 / 電子）

```bash
costco-tracker --db data/costco.db category-insights --segment food --limit 20
costco-tracker --db data/costco.db category-insights --segment electronics --limit 20
```

### 16) 通知預覽（不發通知，只看命中）

```bash
costco-tracker --db data/costco.db alert-preview \
  --min-drop-pct 5 \
  --min-drop-amount 30 \
  --json reports/alert_preview.json
```

### 17) Raw payload 健檢

```bash
costco-tracker --db data/costco.db raw-audit --path raw
```

會額外回報：
- `hidden_price_products`
- `missing_price_products`
- `nested_stock_only_products`
- `stock_status_breakdown`

### 18) 週報（Markdown）

```bash
costco-tracker --db data/costco.db weekly-brief --output reports/weekly_brief.md --days 7
```

### 19) Watchlist 關鍵字建議

```bash
costco-tracker --db data/costco.db suggest-watchlist --segment electronics --limit 20
```

### 20) 歷史最低價與破底

```bash
costco-tracker --db data/costco.db historical-low --segment food --limit 30 --only-new
```

### 21) 單位價格（每 100g / 每 L / 每件）

```bash
costco-tracker --db data/costco.db unit-price --segment food --limit 50
```

### 22) 優惠期間倒數

```bash
costco-tracker --db data/costco.db promo-window --days 14 --segment all --limit 100
```

### 23) 通知冷卻紀錄管理

```bash
costco-tracker --db data/costco.db alert-cooldown list --limit 50
costco-tracker --db data/costco.db alert-cooldown stats --hours 24
costco-tracker --db data/costco.db alert-cooldown cleanup --days 30
```

### 24) 價格趨勢預估（7/14 天）

```bash
costco-tracker --db data/costco.db price-forecast --days-ahead 7 --lookback-days 45 --limit 30
costco-tracker --db data/costco.db price-forecast --days-ahead 14 --lookback-days 60 --limit 30
```

### 25) 類別季節性分析

```bash
costco-tracker --db data/costco.db category-seasonality --years 2 --limit 20
```

### 26) 關鍵字績效排行

```bash
costco-tracker --db data/costco.db keyword-performance --days 30 --limit 20
```

### 27) Schema Drift Guard

```bash
costco-tracker --db data/costco.db schema-drift-guard \
  --path raw \
  --baseline config/schema_baseline.json \
  --update-baseline
```

### 28) Backfill 漏抓日期補回

```bash
costco-tracker --db data/costco.db backfill --path raw --auto-days 30
costco-tracker --db data/costco.db backfill --path raw --start 2026-03-10 --end 2026-03-12
```

### 29) Dashboard V2（互動篩選/搜尋/趨勢圖）

```bash
costco-tracker --db data/costco.db dashboard-v2 --output dashboard/index_v2.html --days 60 --max-rows 1200
```

## 重要文件

- API 抓取與 JSON 化詳細說明：
  [COSTCO_API_TO_JSON_GUIDE_ZH.md](/Users/guoyaoshuo/Desktop/codex/costco-price-tracker/docs/COSTCO_API_TO_JSON_GUIDE_ZH.md)
- 爬蟲 bug 與避雷清單：
  [CRAWLER_BUG_NOTES_ZH.md](/Users/guoyaoshuo/Desktop/codex/costco-price-tracker/docs/CRAWLER_BUG_NOTES_ZH.md)

## 測試

```bash
pytest -q
```

## 注意

- 以台灣站 `costco.com.tw` 為主。
- 只抓公開資訊，請遵守網站條款與 robots 規範。
