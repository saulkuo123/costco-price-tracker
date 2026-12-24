# Costco 爬蟲 Bug 與避雷清單（台灣站）

本文件整理這個專案在強化過程中實際遇到或高機率遇到的問題，包含檢查流程與修正方式。

## 1) 這次實際修到的 bug

### Bug A: 庫存狀態讀錯欄位
- 現象：部分商品明明可售，但系統庫存事件異常少，或永遠都是可售。
- 根因：台灣站常把狀態放在 `stock.stockLevelStatus`，不是 top-level `stockLevelStatus`。
- 修正：
  - 增加 `_infer_availability()`，同時讀 top-level + nested 欄位。
  - 新增 `inStock` / `outOfStock` 正規化判斷。
- 影響：缺貨/補貨追蹤更準確。

### Bug B: API 多頁抓取可能重複
- 現象：極端情況同一 SKU 可能跨頁重複出現，導致抓取數字膨脹。
- 根因：API 分頁不保證完全去重。
- 修正：
  - `_run_tw_search()` 加入 `(sku, product_url)` 去重集合。
  - 若後續頁 `products` 為空，提前結束分頁迴圈。

### Bug C: `price=0` 被誤判成缺價
- 現象：若商品 `value=0`，程式可能改去解析 `formattedValue`，覆蓋原始值。
- 根因：使用 `if not price` 判斷。
- 修正：改成 `if price is None`，保留合法 0 值。

### Bug D: 把 `discountPrice` 誤當成交價
- 現象：部份商品價格異常偏低（例如顯示 74，而非實際售價 305）。
- 根因：台灣站 `discountPrice` 多為折扣額，不是成交價。
- 修正：成交價優先序改為 `price -> basePrice -> discountPrice`。

### Bug E: 排程難以驗證
- 現象：`schedule` 只能常駐，debug 不方便。
- 修正：
  - `--run-once`：立即跑一次後退出。
  - `--until-next-run`：等到指定時間（例如 08:00）跑一次後退出。
  - 排程每個 target 加 `try/except`，單點失敗不拖垮整次流程。

## 2) 爬蟲 debug 流程（建議固定照做）

1. 先驗證 API 是否回 JSON：
```bash
curl -G 'https://www.costco.com.tw/rest/v2/taiwan/products/search' \
  --data-urlencode 'fields=FULL' \
  --data-urlencode 'query=:relevance' \
  --data-urlencode 'currentPage=0' \
  --data-urlencode 'pageSize=5' \
  --data-urlencode 'lang=zh_TW' \
  --data-urlencode 'curr=TWD'
```

2. 先抓 raw，再看 DB：
```bash
costco-tracker --db data/costco.db crawl-config --config config/targets.food-electronics.json --save-raw-dir raw
costco-tracker --db data/costco.db raw-audit --path raw
```

3. 確認匯出不是空檔：
```bash
costco-tracker --db data/costco.db export --csv exports/latest.csv
```
會顯示 `rows=N`；若是 0，先檢查 DB 路徑是否正確、crawl 是否成功。

4. 再做報表與通知驗證：
```bash
costco-tracker --db data/costco.db alert-preview --json reports/alert_preview.json
```

## 3) 爬蟲最常見的風險（履歷答辯可用）

- 反爬與封鎖：
  - 站點可能回 403、驗證頁、空殼 HTML。
  - 對策：優先官方公開 API、重試、節流、raw 留存。

- 欄位漂移（schema drift）：
  - 同一站不同時間欄位可能移動（例如庫存在 nested）。
  - 對策：容錯解析、fallback 欄位、加 raw audit 指標。

- 分頁重複與排序不穩：
  - 翻頁時同商品可能重複。
  - 對策：爬蟲層去重、DB unique key、報表層再校驗。

- 資料時間一致性：
  - 「今天 vs 昨天」要明確定義時區與日期。
  - 對策：固定使用台灣時區日期、報表標明 run_date。

- 空價格不等於錯誤：
  - 可能是 `hidePriceValue` 或會員條件。
  - 對策：分開統計 `missing_price_products` 與 `hidden_price_products`，避免誤報。

## 4) 建議每天 08:00 單次執行（跑完自動結束）

```bash
costco-tracker --db data/costco.db schedule \
  --config config/targets.food-electronics.json \
  --time 08:00 \
  --until-next-run
```

## 5) 這份專案目前的防呆

- `export/export-json` 顯示 `rows=N`，0 筆會明確警告。
- `latest` 查無資料會列出 sample SKU，方便定位問題。
- `raw-audit` 可快速看出：
  - raw 是否有效
  - 類別覆蓋
  - 缺價/隱藏價格比例
  - 庫存欄位型態
