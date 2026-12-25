# 好市多買物筆記

[繁體中文說明](README_CHINESE.md)

This project provides a daily workflow to crawl Costco Taiwan’s full public online catalog, record price and stock history in SQLite, and generate a Traditional Chinese static site. Use the site to find recent price drops, record lows, promotions ending soon, and stock changes. Search for a product to see its price and stock history, or compare the price histories of up to four products.

## Install

With Python 3.11+ and uv installed, run this from the repository root.

```sh
uv sync
```

## Run the daily update

```sh
uv run costco-tracker crawl-all --out data/snapshots &&
uv run costco-tracker db-ingest --snapshots data/snapshots --db data/prices.db &&
uv run costco-tracker build-site --db data/prices.db --out site/
```

`crawl-all` uses Costco Taiwan’s public catalog API and sends crawl requests only to `costco.com.tw`. It waits at least 1.5 seconds between request starts. The default cap is 150 HTTP requests per run, including retries. Use `--max-requests` to set the cap.

### Review an ingest before publishing

| `db-ingest` exit code | Meaning |
| --- | --- |
| `0` | Ingest completed with no skipped or refused batches and no pending absence review. |
| `1` | A database, filesystem, or data processing error occurred. |
| `2` | At least one batch was skipped or refused, or the command arguments were invalid. |
| `3` | Ingest recorded the available data, and a mass absence or smaller catalog baseline still requires confirmation. |

If a catalog shrinkage is genuine, confirm the batch after review. Replace `RUN_ID` with the batch ID from the ingest message.

```sh
uv run costco-tracker db-ingest --snapshots data/snapshots --db data/prices.db --accept-mass-absence RUN_ID
```

### Rebuild the database or inspect events

```sh
uv run costco-tracker db-rebuild --snapshots data/snapshots --db data/prices.db
uv run costco-tracker db-events --db data/prices.db --days 7
uv run costco-tracker db-events --db data/prices.db --days 7 --type restocked
```

`db-rebuild` first compares the snapshots with the existing database. If a stored batch is missing from the snapshots, or its recorded details (such as the product count or finish time) no longer match, the command lists the differences, exits with code `2`, and leaves the database unchanged. Add `--force` only after you confirm that the snapshots are correct.

If the approvals file is missing records that are still stored in the existing database, rebuild and restore them with this command.

```sh
uv run costco-tracker db-rebuild --snapshots data/snapshots --db data/prices.db --restore-approvals-from-db
```

### Preview the site

`build-site` writes HTML, CSS, JavaScript, and JSON to `site/`. Pages load product images from Costco by default. Pass `--images none` to omit them. Serve the files over HTTP so search and charts can load their JSON, then open `http://127.0.0.1:8000/`.

```sh
uv run costco-tracker serve
```

## Publish the site

`deploy/` holds the Cloudflare Workers configuration. With the `cf` CLI installed and signed in, build the site, then upload it. Only the files in `site/` are uploaded.

```sh
cd deploy
cf deploy ../site
```

Every page is served with `X-Robots-Tag: noindex`, so search engines do not list the site.

## Run the tests

GitHub Actions runs the tests on every pull request. Run them locally with this command.

```sh
uv run --extra dev pytest
```

## Data files

| Path | Contents |
| --- | --- |
| `data/snapshots/<RUN_ID>.jsonl.gz` | Compressed product records from a crawl. |
| `data/snapshots/<RUN_ID>.run.json` | Crawl metadata, including whether the run completed. |
| `data/snapshots/mass-absence-approvals.jsonl` | Reviewed absence and baseline decisions, replayed during rebuilds. |
| `data/prices.db` | SQLite database containing imported price and stock history and events. |

## Limitations

The public online catalog provides no in-store prices. About 2,500 products, including some tyres and warehouse-only items, have no published price and appear as **價格未公開**.

Costco rounds its unit prices up to the next NT$0.01, which overstates cheap units by up to about 12% (NT$1,100 for 7,680 sheets is listed as NT$0.15, not NT$0.143). When the quantity in the product name agrees with Costco's figure, the site divides the price by that quantity and labels the result **本站計算**. Otherwise it shows Costco's figure as is.

The compare list is saved only in the visitor's browser. A link with `?ids=` shows the products in the link and leaves the visitor's own list unchanged.

The previous tracker is archived in [legacy/](legacy/README.md).
