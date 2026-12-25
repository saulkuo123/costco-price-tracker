# 好市多買物筆記

[English documentation](README.md)

好市多買物筆記提供每日更新流程，從台灣好市多官網抓取完整公開型錄，將價格與庫存歷史存入 SQLite，再產生繁體中文靜態網站。網站可查看近期降價、歷史低價、即將到期的優惠，以及缺貨、補貨和上下架。搜尋商品即可查看價格與庫存歷史，也可以同時比較最多四項商品的價格走勢。

## 安裝

安裝 Python 3.11 以上版本與 uv，然後在專案根目錄執行。

```sh
uv sync
```

## 每日更新

```sh
uv run costco-tracker crawl-all --out data/snapshots &&
uv run costco-tracker db-ingest --snapshots data/snapshots --db data/prices.db &&
uv run costco-tracker build-site --db data/prices.db --out site/
```

`crawl-all` 透過台灣好市多公開型錄 API 抓取資料，只向 `costco.com.tw` 網域發出爬取請求。每次請求開始時間至少相隔 1.5 秒，每批預設上限為 150 次 HTTP 請求，包含重試。可用 `--max-requests` 設定上限。

### 產生網站前先檢查匯入結果

| `db-ingest` 結束代碼 | 意義 |
| --- | --- |
| `0` | 匯入完成，沒有略過或拒絕的批次，也沒有待確認的商品缺席。 |
| `1` | 資料庫、檔案系統或資料處理發生錯誤。 |
| `2` | 有批次被略過或拒絕，或指令參數無效。 |
| `3` | 已匯入可用資料，仍有大量商品缺席或較小的型錄基準待確認。 |

若已查證型錄確實縮減，可確認該批次。請將 `RUN_ID` 換成匯入訊息中的批次編號。

```sh
uv run costco-tracker db-ingest --snapshots data/snapshots --db data/prices.db --accept-mass-absence RUN_ID
```

### 重建資料庫與查詢事件

```sh
uv run costco-tracker db-rebuild --snapshots data/snapshots --db data/prices.db
uv run costco-tracker db-events --db data/prices.db --days 7
uv run costco-tracker db-events --db data/prices.db --days 7 --type restocked
```

`db-rebuild` 會先比對快照和原資料庫。已入庫的批次在快照裡不見了，或批次資訊（例如商品數、完成時間）對不上時，會列出差異並以結束代碼 `2` 停止，原資料庫不變。確認快照才是正確的，再加上 `--force`。

若核准檔有缺漏，但原資料庫仍保有紀錄，可在重建時一併還原。

```sh
uv run costco-tracker db-rebuild --snapshots data/snapshots --db data/prices.db --restore-approvals-from-db
```

### 在本機預覽網站

`build-site` 將 HTML、CSS、JavaScript 與 JSON 輸出到 `site/`。網站預設從好市多載入商品圖片，可加上 `--images none` 省略圖片。透過 HTTP 提供檔案，讓搜尋和圖表能讀取 JSON。執行後開啟 `http://127.0.0.1:8000/`。

```sh
uv run costco-tracker serve
```

## 上線網站

`deploy/` 是 Cloudflare Workers 的設定。安裝並登入 `cf` 指令後，先建立網站再上傳。只會上傳 `site/` 裡的檔案。

```sh
cd deploy
cf deploy ../site
```

每一頁都會送出 `X-Robots-Tag: noindex`，搜尋引擎不會收錄。

## 執行測試

每個 PR 都會由 GitHub Actions 自動測試。在本機執行：

```sh
uv run --extra dev pytest
```

## 資料檔案

| 路徑 | 內容 |
| --- | --- |
| `data/snapshots/<RUN_ID>.jsonl.gz` | 每批抓取的壓縮商品快照。 |
| `data/snapshots/<RUN_ID>.run.json` | 批次資訊，包含此次抓取是否完整。 |
| `data/snapshots/mass-absence-approvals.jsonl` | 經人工確認的缺席與基準紀錄，重建時會重新套用。 |
| `data/prices.db` | SQLite 資料庫，存放價格與庫存歷史及事件。 |

## 資料限制

官網公開型錄沒有賣場現場售價。約 2,500 項商品沒有公開價格，例如部分輪胎與賣場限定商品，網站會顯示為「價格未公開」。

好市多的單價會無條件進位到分，便宜的單位最多會多出約 12%（1,100 元 7,680 張標成每張 0.15 元，實際約 0.143 元）。品名寫的數量和好市多的標示吻合時，網站改用售價除以數量，並標明「本站計算」；其他商品照好市多的標示顯示。

比較清單只存在使用者自己的瀏覽器。帶 `?ids=` 的網址會照網址顯示，不會改到使用者自己的清單。

舊版已封存在 [legacy/](legacy/README.md)。
