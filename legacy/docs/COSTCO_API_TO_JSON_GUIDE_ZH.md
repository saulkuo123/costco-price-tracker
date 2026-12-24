# Costco API 抓取與 JSON 化完整指南（台灣站優先）

> 適用對象：想把 Costco 商品追蹤做成履歷專案、作品集、或長期資料管線的人。
>
> 本文件以 `https://www.costco.com.tw` 為主，因為台灣站可直接用公開 API。
> 美國站 `costco.com` 常出現 `403 Access Denied`，通常需 anti-bot 服務（例如 Oxylabs）。

---

## 1. 先理解「為什麼你會抓不到資料」

### 1.1 `costco.com` vs `costco.com.tw` 的差異

- `costco.com`：
  - 對自動化請求更敏感。
  - 很容易在 `requests` / `curl` 下拿到 `403 Access Denied`。
  - HTML 可能有防爬、區域限制、動態渲染。

- `costco.com.tw`：
  - 前台是 SPA（前端框架），初始 HTML 只有殼（app shell）。
  - 商品資料主要來自 API。
  - 可直接打公開 endpoint 取得 JSON。

### 1.2 「CSV 是空的」常見根因

1. 你抓的是 HTML，但 HTML 內沒有商品資料。
2. 你抓錯 domain（抓 `costco.com` 被 403）。
3. query 參數不對（例如分類代碼錯誤，回 404 或 totalResults=0）。
4. 程式有抓到 response，但 parser 沒 mapping 到 `products`。
5. DB 內沒有最新商品資料（尚未跑 `crawl` / `crawl-config`，或跑到錯誤 DB 檔）。

快速檢查：

```bash
costco-tracker --db data/costco.db export --csv exports/latest.csv
# 會回報 rows=N；rows=0 代表目前 DB 還沒有可匯出資料
```

---

## 2. 成功抓取 Costco 台灣站 API 的最小路徑

### 2.1 核心 endpoint

```text
GET https://www.costco.com.tw/rest/v2/taiwan/products/search
```

### 2.2 常用 query 參數

- `fields=FULL`
- `query=`（搜尋語法，後面詳解）
- `currentPage=0`
- `pageSize=24`（可調）
- `lang=zh_TW`
- `curr=TWD`
- `category=hot-buys`（可選，某些分類可用）

### 2.3 直接測通（curl）

```bash
curl -G 'https://www.costco.com.tw/rest/v2/taiwan/products/search' \
  --data-urlencode 'fields=FULL' \
  --data-urlencode 'query=:relevance' \
  --data-urlencode 'currentPage=0' \
  --data-urlencode 'pageSize=5' \
  --data-urlencode 'lang=zh_TW' \
  --data-urlencode 'curr=TWD'
```

若成功，會看到 JSON 內有：
- `products`
- `pagination`
- `facets`

---

## 3. `query` 語法：你會用它決定「抓哪一類、怎麼排序」

Costco 站點的 query 常見格式：

```text
:sortKey:facetName:facetCode
```

### 3.1 例子

- 全站相關度排序：
  - `:relevance`

- 指定分類：
  - `:relevance:category:90104`

- 關鍵字：
  - `:relevance:query:coffee`

- 價格升冪：
  - `:price-asc:category:90104`

### 3.2 本專案支援排序 key

- `relevance`
- `price-asc`
- `price-desc`
- `name-asc`
- `name-desc`
- `newest`

> 注意：不同站點/時期可用 sort key 可能略有差異。若出現空結果，先退回 `relevance` 驗證。

---

## 4. 分類代碼怎麼拿（不要手猜）

### 4.1 用 facets 反查（推薦）

先打一筆 `:relevance`，從回傳的 `facets` 裡找 `name == category` 的 values。
每個 value 會有：
- `code`（分類代碼）
- `name`（分類名稱）
- `count`（商品量）
- `query.value`（可直接用）

### 4.2 用專案指令快速拿

```bash
costco-tracker --db data/costco.db discover --limit 80
```

針對食品與電子聚焦：

```bash
costco-tracker --db data/costco.db discover --focus --limit 40
```

保存到 JSON：

```bash
costco-tracker --db data/costco.db discover --focus --json reports/focus_categories.json
```

---

## 5. 抓取流程設計（正確做法）

建議流程：

1. **選分類來源**：
   - URL path（例如 `/c/hot-buys`）
   - query（例如 `?q=:relevance:category:90104`）
2. **轉成 API 查詢策略**：
   - 優先 `category` 參數
   - 次選 `q` 參數
   - 最後 fallback `:relevance`
3. **分頁抓取**：
   - 讀 `pagination.totalPages`
   - 每頁 sleep 避免過度打點
4. **欄位映射**：
   - `name` / `code` / `price` / `url` / `images`
5. **資料落地**：
   - SQLite：`products` + `price_history`
6. **輸出**：
   - CSV/JSON
7. **比價與新品偵測**：
   - 今天 vs 昨天
8. **通知與報表**：
   - Discord/Telegram/Email + MD/JSON report

---

## 6. JSON 轉標準資料模型（Normalization）

### 6.1 Costco 原始欄位（常見）

- `product.name`
- `product.code`
- `product.discountPrice.value`
- `product.price.value`
- `product.basePrice.value`
- `product.url`
- `product.images[]`
- `product.categories[]`

### 6.2 目標欄位（你的履歷需求）

- `name`
- `sku`
- `price`
- `category`
- `product_url`
- `image_url`
- `crawled_at`
- `currency`

### 6.3 建議轉換邏輯

1. `sku = product.code`
2. `price` 優先序：
   - `price.value`
   - `basePrice.value`
   - `discountPrice.value`（很多情況是折扣金額，不是成交價）
3. `currency`：
   - `price.currencyIso`
   - fallback `TWD`
4. `product_url`：
   - `https://www.costco.com.tw` + `product.url`
5. `image_url`：
   - `images[0].url`（若有）
6. `category`：
   - `categories[0].name` 或 code

---

## 7. Python 實作範例（純抓 JSON）

```python
import requests
from datetime import datetime

endpoint = "https://www.costco.com.tw/rest/v2/taiwan/products/search"
params = {
    "fields": "FULL",
    "query": ":relevance:category:90104",
    "currentPage": 0,
    "pageSize": 24,
    "lang": "zh_TW",
    "curr": "TWD",
}

resp = requests.get(endpoint, params=params, timeout=20)
resp.raise_for_status()
payload = resp.json()

rows = []
for p in payload.get("products", []):
    # 台灣站 discountPrice 常為折扣額，成交價優先用 price/basePrice
    price_obj = p.get("price") or p.get("basePrice") or p.get("discountPrice") or {}
    row = {
        "name": p.get("name"),
        "sku": p.get("code"),
        "price": price_obj.get("value"),
        "currency": price_obj.get("currencyIso", "TWD"),
        "category": (p.get("categories") or [{}])[0].get("name"),
        "product_url": "https://www.costco.com.tw" + (p.get("url") or ""),
        "image_url": ((p.get("images") or [{}])[0].get("url") or ""),
        "crawled_at": datetime.now().isoformat(timespec="seconds"),
    }
    rows.append(row)

print("rows:", len(rows))
```

---

## 8. 本專案已內建的 API 能力

### 8.1 單分類抓取（含排序）

```bash
costco-tracker --db data/costco.db crawl \
  --category-url "https://www.costco.com.tw/c/hot-buys" \
  --sort price-asc
```

### 8.2 批次抓取（食品/電子 preset）

```bash
costco-tracker --db data/costco.db crawl-config \
  --config config/targets.food-electronics.json
```

### 8.3 取 raw JSON（證據化）

```bash
costco-tracker --db data/costco.db crawl \
  --category-url "https://www.costco.com.tw/c/hot-buys" \
  --save-raw-dir raw
```

每次會把 API response 落到檔案，方便你：
- 回放 parser bug
- 展示「確實有抓到公開 API 資料」
- 做 schema diff

raw 健檢：

```bash
costco-tracker --db data/costco.db raw-audit --path raw
```

會回傳：
- `total_files`
- `valid_files`
- `total_products_in_raw`
- `distinct_categories_in_raw`
- `hidden_price_products`
- `missing_price_products`
- `nested_stock_only_products`
- `stock_status_breakdown`

Schema drift 告警：

```bash
costco-tracker --db data/costco.db schema-drift-guard \
  --path raw \
  --baseline config/schema_baseline.json \
  --update-baseline
```

Backfill（漏抓日補回）：

```bash
costco-tracker --db data/costco.db backfill --path raw --auto-days 30
```

---

## 9. JSON -> SQLite 的資料庫設計建議

### 9.1 `products`（維度表）

- `sku`（PK）
- `name`
- `category`
- `product_url`
- `image_url`
- `first_seen_at`
- `last_seen_at`

### 9.2 `price_history`（事實表）

- `id`（PK）
- `sku`（FK）
- `price`
- `currency`
- `crawled_at`
- `source_url`

### 9.3 為什麼分兩表

- 商品資訊和價格歷史解耦。
- 查最新價快（join latest time）。
- 比對每日變化容易（按 `DATE(crawled_at)` 分群）。

---

## 10. 每日比價與新品邏輯

### 10.1 價格變動

- 取今天每個 SKU 最晚一筆。
- 取昨天每個 SKU 最晚一筆。
- 比較 `price` 是否不同。

### 10.2 新品上架

- `DATE(first_seen_at) == today`

### 10.3 輸出

- CLI console
- Markdown 報表
- JSON 報表
- 通知（Discord / Telegram / Email）

---

## 11. 排序策略（你的食品/電子分析很需要）

### 11.1 抓取排序

- 追蹤折扣：`price-asc`
- 追蹤新品：`newest`
- 通用 baseline：`relevance`

### 11.2 匯出排序

- `export --order-by price --desc`
- `export-json --order-by fetched_at --desc`

### 11.3 報表排序

可在後處理（Pandas/BI）按：
- `abs(delta)`
- 類別
- 最近更新時間

---

## 12. 食品 / 電子專項強化建議（實作面）

### 12.1 食品方向

重點欄位：
- 單價趨勢（若有容量資訊可再做 unit price）
- 促銷價比率
- 高頻補貨類別（咖啡、飲料、冷凍）

### 12.2 電子方向

重點欄位：
- 價格波動幅度
- 品牌分布
- 周邊配件新品速度

### 12.3 本專案已提供

- `config/targets.food-electronics.json`
- `discover --focus`
- `crawl-config --tag food` / `--tag electronics`

---

## 13. 錯誤處理與除錯清單

### 13.1 API 回 403 / 404 / 空資料

- 403：通常站點策略或 anti-bot。
- 404：分類代碼錯、路徑錯。
- 200 但空：query 語法或 facet code 不存在。

### 13.2 快速檢查順序

1. 先用 `query=:relevance` 測 endpoint 通不通。
2. 再改到 `:relevance:category:<code>`。
3. 印 `pagination.totalResults`。
4. 看 `products` 長度。
5. 保存 raw JSON 再檢 parser。

### 13.3 建議重試策略

- 網路錯誤：指數退避。
- 5xx：重試 2~3 次。
- 4xx：多半是參數或權限，不要盲目重試。

---

## 14. 美國站（costco.com）要怎麼看待

如果你目標是 `costco.com`：

- 單純 `requests` 很容易被擋。
- 你提到的 Oxylabs 文件是可行路線。
- 常見做法是把抓取層換成 proxy scraping API，回來仍是 JSON/HTML，再走同樣 normalize pipeline。

### 14.1 架構上如何整合

- 新增一個 provider：`costco_us_oxylabs`。
- 輸入：關鍵字 / 分類 URL。
- 輸出：跟台灣站一致的標準欄位。
- 存儲層不變（SQLite schema 不需要重設）。

---

## 15. 法規與倫理

- 只抓公開頁。
- 尊重網站條款與 robots 規範。
- 控制頻率，避免高併發。
- 不抓取個資與非公開內容。

---

## 16. 履歷寫法建議（可直接用）

可放在 Resume 的 bullet：

- Built a Costco product tracking pipeline using public APIs, normalizing product snapshots into SQLite with daily price-history diffs.
- Implemented category discovery, configurable batch crawling, raw payload archiving, CSV/JSON exports, and scheduled alerting via Discord/Telegram/Email.
- Added domain-specific focus packs for food and electronics categories with sortable extraction and report generation (JSON/Markdown).

---

## 17. 你可以直接執行的完整範例

```bash
cd /Users/guoyaoshuo/Desktop/codex/costco-price-tracker

# 1) 跑食品/電子批次
costco-tracker --db data/costco.db crawl-config \
  --config config/targets.food-electronics.json \
  --save-raw-dir raw

# 2) 匯出結構化資料
costco-tracker --db data/costco.db export --csv exports/latest_prices.csv --order-by price --desc
costco-tracker --db data/costco.db export-json --json exports/latest_prices.json --order-by fetched_at --desc

# 3) 產生每日差異報表
costco-tracker --db data/costco.db compare \
  --report-json reports/daily_report.json \
  --report-md reports/daily_report.md
```

如果這三步都能穩定跑完，你的「可行性驗證」已經是可交付等級。

---

## 18. 12 功能與對應命令速查

1. 降價排行榜：`costco-tracker drops --limit 20`
2. 新品追蹤：`costco-tracker new-tracker --days 30`
3. 缺貨補貨：`costco-tracker stock-events --days 7`
4. 食品價格指數：`costco-tracker price-index --segment food`
5. 電子監控：`costco-tracker electronics-monitor --days 30`
6. 品牌看板：`costco-tracker brand-dashboard --limit 20`
7. 關鍵字訂閱：`costco-tracker subscribe add --keyword 咖啡 --min-drop-pct 5`
8. 進階通知條件：`costco-tracker compare --notify --min-drop-pct 5 --min-drop-amount 30`
9. 每日摘要（08:00）：`costco-tracker schedule --time 08:00 --config ...`
10. 資料品質：`costco-tracker quality-check`
11. 自動擴分類：`costco-tracker expand-categories --config ... --tag food --limit 5`
12. 本機 Dashboard：`costco-tracker dashboard --output dashboard/index.html`

---

## 19. 追加 5 功能速查

13. 分類洞察：`costco-tracker category-insights --segment food`
14. 通知預覽：`costco-tracker alert-preview --min-drop-pct 5 --json reports/alert_preview.json`
15. Raw 健檢：`costco-tracker raw-audit --path raw`
16. 週報：`costco-tracker weekly-brief --output reports/weekly_brief.md`
17. 關鍵字建議：`costco-tracker suggest-watchlist --segment electronics --limit 20`
