# Costco Taiwan 價格追蹤器（中文使用手冊）

> 台灣 Costco 公開商品頁爬蟲 + 價格資料平台（CSV / SQLite / Dashboard / 通知 / 回測）

- 英文版 README： [README.md](README.md)
- 原始工作記錄版（已保留）： [docs/README_WORKLOG_ZH.md](docs/README_WORKLOG_ZH.md)
- Costco API 轉 JSON 詳解： [docs/COSTCO_API_TO_JSON_GUIDE_ZH.md](docs/COSTCO_API_TO_JSON_GUIDE_ZH.md)
- 爬蟲常見 bug 與避坑： [docs/CRAWLER_BUG_NOTES_ZH.md](docs/CRAWLER_BUG_NOTES_ZH.md)

## 專案亮點

- 專注台灣 Costco，優先走 API，失敗才 HTML fallback。
- 資料流完整：抓取 -> 入庫 -> 比對 -> 通知 -> 視覺化。
- 進階能力齊全：
  - 歷史最低價
  - 單位價格（每 100g / 每 L / 每件）
  - 優惠期間倒數
  - 通知冷卻與去重
  - 預測 + 回測（MAPE）
  - schema drift guard
  - backfill 補抓
- 安全與穩定性保護：URL allowlist、XSS escape、大檔跳過、時區一致化。

## 成果圖

![Dashboard V2 Preview](docs/images/dashboard_v2_preview.svg)

![Pipeline Overview](docs/images/pipeline_overview.svg)

![Verification Snapshot](docs/images/results_snapshot.svg)

## 環境需求

- Python `>= 3.11`
- macOS / Linux 皆可
- 建議使用 virtualenv

## 快速開始

```bash
cd /Users/guoyaoshuo/Desktop/codex/costco-price-tracker
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## 功能分區總覽

### A. 抓取與匯出

- `crawl`：抓單一分類 URL
- `crawl-config`：批次抓設定檔目標
- `discover`：探索 Costco TW 類別代碼
- `export` / `export-json`：匯出最新資料

### B. 價格與商品分析

- `latest`：查某 SKU/URL 最新價格
- `compare`：昨天 vs 今天
- `drops`：降價排行榜
- `new-tracker`：新品追蹤
- `historical-low`：歷史最低價/破底提醒
- `unit-price`：單位價格排行
- `promo-window`：促銷倒數
- `price-forecast`：預估價格趨勢
- `forecast-backtest`：預測回測（MAPE）
- `category-seasonality`：季節性分析
- `keyword-performance`：關鍵字績效

### C. 通知與排程

- `subscribe`：關鍵字訂閱管理
- `alert-preview`：預覽通知（不發送）
- `alert-cooldown`：通知冷卻與去重記錄
- `schedule`：每日自動跑（預設可設 08:00）

### D. 品質與維運

- `quality-check`：資料品質檢查
- `raw-audit`：raw payload 健檢
- `schema-drift-guard`：欄位漂移偵測
- `backfill`：漏抓日期補抓

### E. 視覺化與報告

- `dashboard`
- `dashboard-v2`
- `report`
- `weekly-brief`

## 常用指令（直接可用）

### 1) 批次抓取食品 + 電子

```bash
costco-tracker --db data/costco.db crawl-config \
  --config config/targets.food-electronics.json \
  --max-pages 1 \
  --save-raw-dir raw
```

### 2) 匯出最新價格

```bash
costco-tracker --db data/costco.db export \
  --csv exports/latest_prices.csv \
  --order-by price --desc

costco-tracker --db data/costco.db export-json \
  --json exports/latest_prices.json \
  --order-by fetched_at --desc
```

### 3) 只看重要降價並發通知

```bash
costco-tracker --db data/costco.db compare \
  --notify \
  --min-drop-pct 5 \
  --min-drop-amount 30 \
  --report-json reports/daily.json \
  --report-md reports/daily.md
```

### 4) 你偏好的食品/電子強化分析

```bash
costco-tracker --db data/costco.db historical-low --segment food --only-new --limit 30
costco-tracker --db data/costco.db unit-price --segment food --limit 50
costco-tracker --db data/costco.db price-index --segment food --days 30
costco-tracker --db data/costco.db electronics-monitor --days 30 --limit 20
```

### 5) 預測與回測

```bash
costco-tracker --db data/costco.db price-forecast \
  --days-ahead 7 --lookback-days 45 --segment all --limit 30

costco-tracker --db data/costco.db forecast-backtest \
  --days-ahead 1 --lookback-days 120 --min-train-points 3
```

### 6) 每天台灣早上 08:00 自動跑

```bash
costco-tracker --db data/costco.db schedule \
  --config config/targets.food-electronics.json \
  --time 08:00 \
  --save-raw-dir raw \
  --report-dir reports \
  --min-drop-pct 5 \
  --min-drop-amount 30
```

## 通知設定（Discord / Telegram / Email）

請在 `.env` 設定：

- Discord：`DISCORD_WEBHOOK_URL`
- Telegram：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`
- Email：`SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`EMAIL_FROM`、`EMAIL_TO`

## 驗證成果（本地）

使用 Python 3.12 驗證：

```bash
python3.12 -m pytest -q
# 32 passed

python3.12 -m costco_tracker.cli --db data/verify_10features.db forecast-backtest \
  --days-ahead 1 --lookback-days 120 --min-train-points 3
# backtest: mape=1.89%, pass_lt15=True
```

## 履歷可寫重點

- 建置台灣 Costco 價格追蹤平台，支援排程、通知、分析、視覺化。
- 實作 schema drift guard、backfill、alert cooldown 等可維運能力。
- 導入預測回測指標（MAPE）並達成 `< 15%` 目標（驗證資料集）。

## 疑難排解

### 問題：`dataclass() got an unexpected keyword argument 'slots'`

原因：你用了 Python 3.9/3.10。

解法：切換到 Python 3.11+，例如：

```bash
/Library/Frameworks/Python.framework/Versions/3.12/bin/python3
```

## 免責與使用邊界

- 僅抓取公開商品頁資料。
- 請遵守網站使用條款與當地法規。
- 本專案用途以學習、研究、履歷展示為主。
