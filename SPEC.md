# costco-price-tracker - Phase 1 redesign

## Goals

Turn this repo into a **public Costco Taiwan price-history website**: a static
site that anyone can open, rebuilt every day from data the crawler collects.
Reuse the existing code where it is sound (`crawler.py` API calls,
`storage.py` SQLite schema, URL allowlist, HTML escaping); simplify or remove
what does not serve that goal.

Do the work in this order. Each item should be its own small task.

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
3. **Static site generator.** Add a `build-site --db <db> --out site/` command
   that writes plain HTML/CSS/JS (no server, no build step, no CDN required):
   - home page sections: today's price drops, all-time lows, new arrivals,
     products that disappeared; plus a search box over all products;
   - one page per product with its price-history chart and unit price
     (e.g. NT$ per 100 g) when it can be parsed from the name;
   - a `data/products.json` index the search box loads;
   - all UI text in Traditional Chinese; mobile-friendly.
   Escape every string that comes from Costco data.
4. **Clean up.** Remove `price-forecast`, `forecast-backtest` and
   `category-seasonality` (not credible with this little history), and the
   old `dashboard` (keep the ideas that `build-site` reuses). Update tests
   to match.
5. **README.** Rewrite `README.md` and `README_CHINESE.md` around the new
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
