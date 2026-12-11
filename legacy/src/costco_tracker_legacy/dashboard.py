from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .storage import SQLiteStore


def generate_dashboard_html(store: SQLiteStore, output_path: str | Path, days: int = 30) -> Path:
    drops = store.get_price_drop_rank(limit=20)
    new_products = store.get_new_product_tracking(days=days, limit=30)
    stock_events = store.get_stock_events(days=days, limit=30)
    food_index = store.get_daily_price_index(segment="food", days=days)
    electronics_index = store.get_daily_price_index(segment="electronics", days=days)
    brands = store.get_brand_dashboard(limit=20)
    quality = store.get_quality_report()

    payload: dict[str, Any] = {
        "drops": drops,
        "new_products": new_products,
        "stock_events": stock_events,
        "food_index": food_index,
        "electronics_index": electronics_index,
        "brands": brands,
        "quality": quality,
    }

    html = _render_html(payload)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return target


def _render_html(payload: dict[str, Any]) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Costco TW Tracker Dashboard</title>
  <style>
    :root {{
      --bg: #f4f7f9;
      --card: #ffffff;
      --ink: #13293d;
      --sub: #54728c;
      --accent: #005dab;
      --good: #1b8f5a;
      --bad: #c53d3d;
    }}
    body {{
      margin: 0;
      font-family: "Noto Sans TC", "Segoe UI", sans-serif;
      background: radial-gradient(circle at top left, #dbeaff, transparent 40%), var(--bg);
      color: var(--ink);
    }}
    .wrap {{
      max-width: 1200px;
      margin: 0 auto;
      padding: 24px;
    }}
    h1 {{
      margin: 0 0 12px 0;
    }}
    .muted {{
      color: var(--sub);
      margin-bottom: 16px;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(12, 1fr);
      gap: 12px;
    }}
    .card {{
      background: var(--card);
      border-radius: 12px;
      padding: 14px;
      box-shadow: 0 4px 14px rgba(6, 33, 57, 0.08);
    }}
    .kpi {{
      grid-column: span 3;
    }}
    .half {{
      grid-column: span 6;
    }}
    .full {{
      grid-column: span 12;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }}
    th, td {{
      border-bottom: 1px solid #e8eef4;
      text-align: left;
      padding: 6px 4px;
    }}
    th {{
      color: var(--sub);
      font-weight: 600;
    }}
    .neg {{
      color: var(--good);
      font-weight: 600;
    }}
    .warn {{
      color: var(--bad);
      font-weight: 600;
    }}
    @media (max-width: 900px) {{
      .kpi, .half, .full {{
        grid-column: span 12;
      }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Costco Taiwan Price Tracker Dashboard</h1>
    <div class="muted">Auto-generated local dashboard from SQLite</div>
    <div class="grid">
      <div class="card kpi"><h3>Total Products</h3><div id="kpi-total"></div></div>
      <div class="card kpi"><h3>Null Price Ratio</h3><div id="kpi-null"></div></div>
      <div class="card kpi"><h3>Unavailable Products</h3><div id="kpi-unavailable"></div></div>
      <div class="card kpi"><h3>Quality Status</h3><div id="kpi-quality"></div></div>

      <div class="card half">
        <h3>Food Index (Daily Avg)</h3>
        <table id="tbl-food"></table>
      </div>
      <div class="card half">
        <h3>Electronics Index (Daily Avg)</h3>
        <table id="tbl-elec"></table>
      </div>

      <div class="card half">
        <h3>Top Price Drops</h3>
        <table id="tbl-drops"></table>
      </div>
      <div class="card half">
        <h3>Stock Events (7d)</h3>
        <table id="tbl-stock"></table>
      </div>

      <div class="card full">
        <h3>Brand Dashboard</h3>
        <table id="tbl-brands"></table>
      </div>
    </div>
  </div>
  <script>
    const data = {data_json};

    const q = (id) => document.getElementById(id);
    const fmt = (n) => n == null ? "N/A" : Number(n).toFixed(2);

    q("kpi-total").textContent = data.quality.total_products;
    q("kpi-null").textContent = (data.quality.latest_null_price_ratio * 100).toFixed(1) + "%";
    q("kpi-unavailable").textContent = data.quality.unavailable_products;
    q("kpi-quality").innerHTML = data.quality.status === "OK"
      ? '<span class="neg">OK</span>'
      : '<span class="warn">WARN</span>';

    function renderTable(elId, headers, rows) {{
      const el = q(elId);
      const head = "<tr>" + headers.map(h => `<th>${{h}}</th>`).join("") + "</tr>";
      const body = rows.map(r => "<tr>" + r.map(c => `<td>${{c}}</td>`).join("") + "</tr>").join("");
      el.innerHTML = head + body;
    }}

    renderTable("tbl-food", ["Date", "Avg", "Count"], data.food_index.slice(-10).map(r => [r.date, fmt(r.avg_price), r.count]));
    renderTable("tbl-elec", ["Date", "Avg", "Count"], data.electronics_index.slice(-10).map(r => [r.date, fmt(r.avg_price), r.count]));
    renderTable("tbl-drops", ["Name", "Drop %", "Old", "New"], data.drops.slice(0, 10).map(r => [r.name, `-${{r.drop_pct.toFixed(1)}}%`, fmt(r.old_price), fmt(r.new_price)]));
    renderTable("tbl-stock", ["Time", "Type", "Name"], data.stock_events.slice(0, 10).map(r => [r.crawled_at, r.event_type, r.name]));
    renderTable("tbl-brands", ["Brand", "Products", "Avg Price", "Changed 7d"], data.brands.slice(0, 20).map(r => [r.brand, r.product_count, fmt(r.avg_price), r.changed_skus_7d]));
  </script>
</body>
</html>
"""
