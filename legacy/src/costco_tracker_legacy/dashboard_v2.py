from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .storage import SQLiteStore


def generate_dashboard_v2_html(
    store: SQLiteStore,
    output_path: str | Path,
    days: int = 30,
    max_rows: int = 1200,
) -> Path:
    latest_rows = [
        {k: row[k] for k in row.keys()}
        for row in store._fetch_latest_rows(order_by="fetched_at", descending=True)[:max_rows]  # noqa: SLF001
    ]
    food_index = store.get_daily_price_index(segment="food", days=days)
    elec_index = store.get_daily_price_index(segment="electronics", days=days)
    quality = store.get_quality_report()
    payload: dict[str, Any] = {
        "latest_rows": latest_rows,
        "food_index": food_index,
        "electronics_index": elec_index,
        "quality": quality,
    }
    html = _render(payload)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return target


def _render(payload: dict[str, Any]) -> str:
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Costco TW Dashboard V2</title>
  <style>
    :root {{
      --bg: #f7f7f5;
      --ink: #1f2b2d;
      --muted: #66797d;
      --card: #ffffff;
      --accent: #0077b6;
      --accent2: #ff7f11;
      --line: #d8e0e3;
    }}
    body {{
      margin: 0;
      background: linear-gradient(135deg, #eef8ff 0%, #f8f7f1 60%, #fff 100%);
      color: var(--ink);
      font-family: "Noto Sans TC", "PingFang TC", "Segoe UI", sans-serif;
    }}
    .wrap {{ max-width: 1280px; margin: 0 auto; padding: 24px; }}
    .headline {{ display: flex; justify-content: space-between; align-items: baseline; gap: 16px; }}
    .headline h1 {{ margin: 0; font-size: 30px; letter-spacing: 0.4px; }}
    .muted {{ color: var(--muted); }}
    .kpis {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-top: 14px; }}
    .card {{
      background: var(--card);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 14px;
      box-shadow: 0 6px 14px rgba(14, 47, 56, 0.07);
    }}
    .k-title {{ font-size: 13px; color: var(--muted); }}
    .k-value {{ font-size: 28px; font-weight: 700; margin-top: 6px; }}
    .grid {{ display: grid; grid-template-columns: 1.15fr 1fr; gap: 12px; margin-top: 12px; }}
    .controls {{ display: grid; grid-template-columns: 1.3fr 0.8fr 1fr; gap: 8px; margin-bottom: 10px; }}
    .controls input, .controls select {{
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 10px;
      font-size: 14px;
      padding: 10px;
      background: #fff;
    }}
    .table-wrap {{ max-height: 580px; overflow: auto; border: 1px solid var(--line); border-radius: 10px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ border-bottom: 1px solid #edf1f2; text-align: left; padding: 8px 6px; }}
    th {{ position: sticky; top: 0; background: #f9fbfb; z-index: 2; font-weight: 600; color: #4f6368; }}
    .chip {{ display: inline-block; border-radius: 999px; padding: 3px 8px; font-size: 12px; }}
    .on {{ background: #e6f7ef; color: #0e7a49; }}
    .off {{ background: #fff1ef; color: #b43232; }}
    .chart-box canvas {{ width: 100%; height: 280px; border: 1px solid var(--line); border-radius: 10px; background: #fff; }}
    .hint {{ margin-top: 8px; font-size: 12px; color: var(--muted); }}
    @media (max-width: 980px) {{
      .kpis {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .grid {{ grid-template-columns: 1fr; }}
      .controls {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="headline">
      <h1>Costco Taiwan Dashboard V2</h1>
      <div class="muted">Interactive search/filter + trend chart</div>
    </div>

    <div class="kpis">
      <div class="card"><div class="k-title">Total Products</div><div class="k-value" id="k-total"></div></div>
      <div class="card"><div class="k-title">Null Price Ratio</div><div class="k-value" id="k-null"></div></div>
      <div class="card"><div class="k-title">Unavailable</div><div class="k-value" id="k-off"></div></div>
      <div class="card"><div class="k-title">Quality</div><div class="k-value" id="k-quality"></div></div>
    </div>

    <div class="grid">
      <div class="card">
        <div class="controls">
          <input id="search" placeholder="搜尋商品名稱 / SKU / 品牌" />
          <select id="segment">
            <option value="all">全部</option>
            <option value="food">食品</option>
            <option value="electronics">電子</option>
          </select>
          <select id="category"></select>
        </div>
        <div class="table-wrap">
          <table id="tbl">
            <thead><tr><th>SKU</th><th>名稱</th><th>品牌</th><th>分類</th><th>價格</th><th>狀態</th><th>更新時間</th></tr></thead>
            <tbody></tbody>
          </table>
        </div>
        <div class="hint" id="result-hint"></div>
      </div>
      <div class="card chart-box">
        <h3 style="margin-top:0;">食品 vs 電子價格均值趨勢</h3>
        <canvas id="line" width="560" height="280"></canvas>
        <div class="hint">藍線：食品，橘線：電子（最近區間）</div>
      </div>
    </div>
  </div>

  <script>
    const data = {data_json};
    const FOOD_KEYS = ["食品","飲","零食","咖啡","茶","餅乾","冷凍","冷藏","沖泡","米","麵"];
    const ELEC_KEYS = ["電子","電腦","手機","平板","電視","耳機","家電","鍵盤","滑鼠","充電","電"];
    const rows = data.latest_rows || [];
    const q = (id) => document.getElementById(id);
    const fmt = (n) => n == null ? "N/A" : Number(n).toFixed(2);
    const esc = (v) => String(v ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
    const safeHref = (raw) => {{
      try {{
        const u = new URL(String(raw || ""), window.location.origin);
        if (u.protocol !== "http:" && u.protocol !== "https:") return "#";
        return u.href;
      }} catch (_) {{
        return "#";
      }}
    }};

    q("k-total").textContent = data.quality.total_products;
    q("k-null").textContent = (data.quality.latest_null_price_ratio * 100).toFixed(1) + "%";
    q("k-off").textContent = data.quality.unavailable_products;
    q("k-quality").textContent = data.quality.status;

    const categories = ["全部", ...new Set(rows.map(r => r.category || "(Unknown)"))];
    const categorySelect = q("category");
    categorySelect.innerHTML = "";
    categories.forEach((c) => {{
      const opt = document.createElement("option");
      opt.value = String(c);
      opt.textContent = String(c);
      categorySelect.appendChild(opt);
    }});

    function inSegment(category, segment) {{
      const c = (category || "");
      if (segment === "food") return FOOD_KEYS.some(k => c.includes(k));
      if (segment === "electronics") return ELEC_KEYS.some(k => c.includes(k));
      return true;
    }}

    function applyFilter() {{
      const keyword = q("search").value.trim().toLowerCase();
      const segment = q("segment").value;
      const cat = q("category").value;
      const filtered = rows.filter(r => {{
        if (!inSegment(r.category, segment)) return false;
        if (cat !== "全部" && (r.category || "(Unknown)") !== cat) return false;
        if (!keyword) return true;
        return [r.sku, r.name, r.brand, r.category].some(v => String(v || "").toLowerCase().includes(keyword));
      }});
      renderRows(filtered.slice(0, 500));
      q("result-hint").textContent = `顯示 ${{Math.min(filtered.length, 500)}} / ${{filtered.length}} 筆`;
    }}

    function renderRows(items) {{
      const html = items.map(r => `
        <tr>
          <td>${{esc(r.sku)}}</td>
          <td><a href="${{safeHref(r.product_url)}}" target="_blank" rel="noreferrer noopener">${{esc(r.name)}}</a></td>
          <td>${{esc(r.brand || "")}}</td>
          <td>${{esc(r.category || "")}}</td>
          <td>${{r.price == null ? "N/A" : fmt(r.price)}}</td>
          <td>${{Number(r.is_available) === 1 ? '<span class="chip on">可售</span>' : '<span class="chip off">缺貨</span>'}}</td>
          <td>${{esc(r.fetched_at)}}</td>
        </tr>
      `).join("");
      q("tbl").querySelector("tbody").innerHTML = html;
    }}

    function drawLineChart() {{
      const cvs = q("line");
      const ctx = cvs.getContext("2d");
      const food = data.food_index || [];
      const elec = data.electronics_index || [];
      const labels = [...new Set([...food.map(x => x.date), ...elec.map(x => x.date)])].sort();
      const fMap = Object.fromEntries(food.map(x => [x.date, x.avg_price]));
      const eMap = Object.fromEntries(elec.map(x => [x.date, x.avg_price]));
      const fVals = labels.map(d => fMap[d] ?? null);
      const eVals = labels.map(d => eMap[d] ?? null);
      const all = [...fVals, ...eVals].filter(v => v != null);
      if (!all.length) return;

      const pad = 34;
      const w = cvs.width;
      const h = cvs.height;
      const min = Math.min(...all);
      const max = Math.max(...all);
      const span = Math.max(1, max - min);
      const xAt = (i) => pad + (i / Math.max(1, labels.length - 1)) * (w - 2 * pad);
      const yAt = (v) => h - pad - ((v - min) / span) * (h - 2 * pad);

      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = "#d5dde0";
      ctx.lineWidth = 1;
      for (let i = 0; i < 4; i++) {{
        const y = pad + ((h - 2 * pad) / 3) * i;
        ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(w - pad, y); ctx.stroke();
      }}

      const draw = (vals, color) => {{
        ctx.strokeStyle = color;
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        let started = false;
        vals.forEach((v, i) => {{
          if (v == null) return;
          const x = xAt(i), y = yAt(v);
          if (!started) {{ ctx.moveTo(x, y); started = true; }}
          else ctx.lineTo(x, y);
        }});
        ctx.stroke();
      }};
      draw(fVals, "#0077b6");
      draw(eVals, "#ff7f11");
    }}

    ["search", "segment", "category"].forEach(id => q(id).addEventListener("input", applyFilter));
    applyFilter();
    drawLineChart();
  </script>
</body>
</html>
"""
