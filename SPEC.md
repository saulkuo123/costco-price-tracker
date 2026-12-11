# costco-price-tracker - Phase 1 redesign

## Goals

Turn this repo into a **public Costco Taiwan price-history website**: a static
site that anyone can open, rebuilt every day from data the crawler collects.
Reuse the existing code where it is sound (`crawler.py` API calls,
`storage.py` SQLite schema, URL allowlist, HTML escaping); simplify or remove
what does not serve that goal.

Do the work in this order. Each item should be its own small task.
**Every other task depends on task 1** (until it lands, the test suite is
red and no other task can pass verification). Task 6 depends on 5, and
task 7 comes last.

1. **Fix the two failing tests** (`tests/test_advanced_features.py::test_stock_events_and_subscription_flow`
   and `tests/test_service.py::test_preview_alerts_filters_stock_events_by_run_date`).
   Find the real cause (likely date / time-zone handling); do not just delete
   or loosen the assertions.
2. **Full-catalog crawl.** Add a `crawl-all` CLI command that discovers every
   Costco Taiwan category through the public REST API
   (`https://www.costco.com.tw/rest/v2/taiwan/...`) and walks *all* result
   pages of each, instead of the hand-picked list in `config/targets.*.json`.
   Requirements: a polite delay between requests (default 1.5 s), a hard cap
   on total requests per run, retries with back-off, and it must keep going
   when one category fails. Unit-test it with recorded JSON fixtures under
   `tests/fixtures/` (copy a few existing files from `raw/` there); tests must
   never touch the network.
3. **Richer product data** (depends on 2). Store these fields from the API
   response on every snapshot, with a schema migration that keeps existing
   databases working:
   - `averageRating`, `numberOfReviews`;
   - `basePrice` (regular price) next to `price` (current price);
   - promotions: `couponDiscount` value plus `discountStartDate` /
     `discountEndDate` (store as Asia/Taipei times);
   - stock: `stock.stockLevelStatus`;
   - channel flags: `warehousePickupOnly`, `warehouseFulfilled`,
     `availableForPickup` (the API has **no in-store price**; only record
     these flags, never invent a store price);
   - `pricePerUnit` / `unitType` when present.
   Missing fields must be stored as NULL, never crash the crawl. Test with
   fixtures that include and omit each field.
4. **Stock tracking** (depends on 3). From consecutive snapshots, record
   stock events: went out of stock, restocked, disappeared from the catalog,
   reappeared. Expose `stock-events --days N` in the CLI. Reuse the existing
   `stock_history` / `stock_events` tables if they fit.
5. **Static site generator** (depends on 3 and 4). Add a
   `build-site --db <db> --out site/` command that writes plain HTML/CSS/JS
   (no server, no build step, no CDN; any chart code must be vendored or
   hand-written in the repo):
   - home page sections: today's price drops, all-time lows, promotions
     ending within 3 days, new arrivals, restocked today, out of stock,
     disappeared; plus a search box over all products;
   - one page per product: price-history chart with **promotion periods
     shaded** and regular price shown as a second line; a stock timeline
     (in stock / out of stock bands); rating and review count; unit price;
     channel badges (online only / warehouse pickup only);
   - a **compare page**: pick up to 4 products (from search) and overlay
     their price histories on one chart; the selection is kept in the URL
     so it can be shared;
   - a `data/products.json` index the search box and compare page load;
   - all UI text in Traditional Chinese; mobile-friendly.
   Escape every string that comes from Costco data.
   If this is too big for one task, split it into "core pages" and
   "compare page + stock timeline", the second depending on the first.
6. **Clean up.** Remove `price-forecast`, `forecast-backtest` and
   `category-seasonality` (not credible with this little history), and the
   old `dashboard` (keep the ideas that `build-site` reuses). Update tests
   to match.
7. **README.** Rewrite `README.md` and `README_CHINESE.md` around the new
   purpose: what the site shows, how to run `crawl-all` and `build-site`
   locally. Remove the absolute local path
   (`/Users/guoyaoshuo/...`) and the unsupported "MAPE 1.89%" and test-count
   badges.

## Constraints

- Do not touch: `.env`, `.git`, `.orkestra`, `.github/` (the daily GitHub
  Actions workflow will be added by hand later), and anything outside this
  repository.
- Python 3.11+ (run everything through `uv run`; the system `python3` may be older), keep the existing dependencies (`requests`, `beautifulsoup4`);
  add a new dependency only if it is clearly necessary.
- No test may use the network. No real credentials anywhere.
- Keep the crawler restricted to Costco domains (existing allowlist).

## Acceptance

`uv run --with pytest pytest -q` passes, `costco-tracker build-site` produces a working
`site/index.html` from a test database, and the README describes the new flow.
