# Costco Taiwan Price Tracker

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Focus](https://img.shields.io/badge/Market-Taiwan%20Costco-0E7A49)
![Tests](https://img.shields.io/badge/Tests-32%20passed-2E7D32)
![Forecast](https://img.shields.io/badge/Backtest%20MAPE-1.89%25-1565C0)

A portfolio-ready Costco Taiwan crawler and analytics system for **public product pages only**.

This project collects product snapshots into SQLite, compares daily price changes, and delivers insights through CSV/JSON exports, dashboards, reports, and notifications.

- Chinese manual: [README_CHINESE.md](README_CHINESE.md)
- Original worklog-style README (preserved): [docs/README_WORKLOG_ZH.md](docs/README_WORKLOG_ZH.md)
- API to JSON guide (Chinese): [docs/COSTCO_API_TO_JSON_GUIDE_ZH.md](docs/COSTCO_API_TO_JSON_GUIDE_ZH.md)
- Crawler bug notes (Chinese): [docs/CRAWLER_BUG_NOTES_ZH.md](docs/CRAWLER_BUG_NOTES_ZH.md)

## Why this project

- Focuses on Taiwan Costco catalog and category ecosystem.
- Implements full data loop: `crawl -> store -> compare -> alert -> dashboard`.
- Adds practical operations features for real usage: cooldown dedupe, schema drift guard, and backfill.
- Includes test coverage and model backtesting for credibility in resumes/interviews.

## Visual demo

### Dashboard V2 preview

![Dashboard V2 Preview](docs/images/dashboard_v2_preview.svg)

### Data pipeline overview

![Pipeline Overview](docs/images/pipeline_overview.svg)

### Verification snapshot

![Verification Snapshot](docs/images/results_snapshot.svg)

## Feature map

| Category | Capabilities |
| --- | --- |
| Crawling | API-first Costco TW crawl, HTML fallback, category discovery, raw payload archive |
| Storage | Product dimension, price history, stock status/events, alert dispatch log |
| Analytics | Historical low, unit price, promo window, forecast/backtest, seasonality, keyword performance |
| Reliability | Schema drift guard, backfill missing days, alert cooldown/deduplication |
| Delivery | CSV/JSON export, markdown reports, dashboard/dashboard-v2, Discord/Telegram/Email notifications |

## Quick start

```bash
cd /Users/guoyaoshuo/Desktop/codex/costco-price-tracker
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## Usage cookbook

### 1) Crawl target categories (food + electronics)

```bash
costco-tracker --db data/costco.db crawl-config \
  --config config/targets.food-electronics.json \
  --max-pages 1 \
  --save-raw-dir raw
```

### 2) Export latest data

```bash
costco-tracker --db data/costco.db export \
  --csv exports/latest_prices.csv \
  --order-by price --desc

costco-tracker --db data/costco.db export-json \
  --json exports/latest_prices.json \
  --order-by fetched_at --desc
```

### 3) Daily compare + notification

```bash
costco-tracker --db data/costco.db compare \
  --notify \
  --min-drop-pct 5 \
  --min-drop-amount 30 \
  --report-json reports/daily.json \
  --report-md reports/daily.md
```

### 4) High-value analytics commands

```bash
costco-tracker --db data/costco.db historical-low --segment food --only-new
costco-tracker --db data/costco.db unit-price --segment food --limit 50
costco-tracker --db data/costco.db promo-window --days 14 --limit 100
costco-tracker --db data/costco.db price-forecast --days-ahead 7 --lookback-days 45
costco-tracker --db data/costco.db forecast-backtest --days-ahead 1 --lookback-days 120
```

### 5) Dashboard generation

```bash
costco-tracker --db data/costco.db dashboard --output dashboard/index.html
costco-tracker --db data/costco.db dashboard-v2 --output dashboard/index_v2.html
```

### 6) Run every day at 08:00 (Taipei)

```bash
costco-tracker --db data/costco.db schedule \
  --config config/targets.food-electronics.json \
  --time 08:00 \
  --save-raw-dir raw \
  --report-dir reports \
  --min-drop-pct 5 \
  --min-drop-amount 30
```

## Verification results (local)

Commands executed with Python 3.12:

```bash
python3.12 -m pytest -q
# 32 passed

python3.12 -m costco_tracker.cli --db data/verify_10features.db forecast-backtest \
  --days-ahead 1 --lookback-days 120 --min-train-points 3
# backtest: mape=1.89%, pass_lt15=True
```

## Safety and compliance notes

- Crawls **public product pages only**.
- URL host allowlist is enforced for Costco domains.
- Dashboard output escapes untrusted text and validates links.
- Schema drift detection and large-file safeguards are included.

## Troubleshooting

### `dataclass() got an unexpected keyword argument 'slots'`

You are likely running Python 3.9/3.10. This project requires Python 3.11+.

```bash
python3 --version
# if lower than 3.11, switch interpreter
```

On macOS, one working path in this workspace is:

```bash
/Library/Frameworks/Python.framework/Versions/3.12/bin/python3
```

## Project structure

```text
src/costco_tracker/      # crawler, storage, cli, service, notifier, scheduler
config/                  # target presets and schema baseline
tests/                   # pytest test suite
docs/                    # guides, bug notes, retrospective, worklog copy
dashboard/               # generated HTML dashboards
data/                    # local SQLite databases
raw/                     # raw API payload archives
reports/                 # generated report files
```

## Resume-friendly summary

Built a production-style Taiwan Costco price tracking platform with API crawling, change detection, analytical modules, scheduler-based automation, and reporting/dashboard delivery, plus reliability controls (schema drift guard, backfill, cooldown dedupe) and quantitative forecast backtesting.
