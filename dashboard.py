"""
Paper Trader Dashboard.

Read-only Flask web app that shows the state of the paper trader:
  - Current status (cash, BTC held, equity, anchor)
  - Equity curve chart
  - Recent fills table
  - Error log

Runs as a separate Railway service from the bot. Both share the SQLite DB
via a mounted volume.

Start:  gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 dashboard:app
Local:  python dashboard.py
"""
import os
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, render_template_string, jsonify

from state import PaperTraderState


logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

DB_PATH = os.environ.get("PAPER_TRADER_DB", "./paper_trader.db")

app = Flask(__name__)


def get_state() -> PaperTraderState:
    return PaperTraderState(DB_PATH)


INDEX_HTML = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Paper Trader Dashboard</title>
  <style>
    :root {
      --navy: #243F72;
      --grey: #F2F2F2;
      --pos: #2a8f3d;
      --neg: #c33c2e;
      --border: #d1d5db;
    }
    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif;
      margin: 0; padding: 20px; background: #fafafa; color: #222;
    }
    h1 { margin: 0 0 8px; color: var(--navy); font-size: 24px; }
    .sub { color: #666; font-size: 13px; margin-bottom: 20px; }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 12px; margin-bottom: 24px;
    }
    .card {
      background: white; border: 1px solid var(--border); border-radius: 8px;
      padding: 14px;
    }
    .card .k { font-size: 11px; color: #666; text-transform: uppercase; letter-spacing: 0.5px; }
    .card .v { font-size: 20px; font-weight: 600; color: var(--navy); margin-top: 4px; }
    .card .v.pos { color: var(--pos); }
    .card .v.neg { color: var(--neg); }
    .section {
      background: white; border: 1px solid var(--border); border-radius: 8px;
      padding: 16px; margin-bottom: 20px;
    }
    .section h2 { margin: 0 0 12px; font-size: 16px; color: var(--navy); }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th { text-align: left; padding: 6px 8px; background: var(--grey); font-weight: 600; }
    td { padding: 6px 8px; border-bottom: 1px solid var(--border); }
    td.r { text-align: right; font-variant-numeric: tabular-nums; }
    .buy { color: var(--pos); font-weight: 600; }
    .sell { color: var(--neg); font-weight: 600; }
    .err-row td { background: #fef2f2; }
    .chart { width: 100%; height: 320px; }
    .refresh {
      display: inline-block; padding: 4px 10px; background: var(--navy);
      color: white; border-radius: 4px; text-decoration: none; font-size: 12px;
      margin-left: 8px;
    }
    .stale { color: #c33c2e; font-size: 11px; margin-left: 8px; }
    @media (max-width: 600px) {
      body { padding: 12px; }
      .card .v { font-size: 16px; }
      table { font-size: 11px; }
      th, td { padding: 4px; }
    }
  </style>
</head>
<body>
  <h1>Paper Trader Dashboard</h1>
  <div class="sub">
    Last refresh: <span id="refresh-ts">{{ now }}</span>
    <a href="javascript:location.reload()" class="refresh">Refresh</a>
    <span id="stale-warning" class="stale" style="display:none"></span>
  </div>

  <div class="grid">
    <div class="card"><div class="k">Equity</div><div class="v {{ 'pos' if pnl > 0 else ('neg' if pnl < 0 else '') }}">${{ '{:,.2f}'.format(equity) }}</div></div>
    <div class="card"><div class="k">Net P&amp;L</div><div class="v {{ 'pos' if pnl > 0 else ('neg' if pnl < 0 else '') }}">{{ '+' if pnl >= 0 else '' }}${{ '{:,.2f}'.format(pnl) }}</div></div>
    <div class="card"><div class="k">Return</div><div class="v {{ 'pos' if pnl > 0 else ('neg' if pnl < 0 else '') }}">{{ '+' if pnl >= 0 else '' }}{{ '{:.2f}'.format(return_pct) }}%</div></div>
    <div class="card"><div class="k">Cash</div><div class="v">${{ '{:,.2f}'.format(cash) }}</div></div>
    <div class="card"><div class="k">BTC Held</div><div class="v">{{ '{:.6f}'.format(base_size) }}</div></div>
    <div class="card"><div class="k">BTC Value</div><div class="v">${{ '{:,.2f}'.format(base_value) }}</div></div>
    <div class="card"><div class="k">Current Price</div><div class="v">${{ '{:,.2f}'.format(last_price) }}</div></div>
    <div class="card"><div class="k">Grid Anchor</div><div class="v">{{ anchor_display }}</div></div>
    <div class="card"><div class="k">Deployed</div><div class="v">${{ '{:,.2f}'.format(deployed) }} / ${{ '{:,.0f}'.format(max_position) }}</div></div>
    <div class="card"><div class="k">Trades</div><div class="v">{{ fill_count }}</div></div>
  </div>

  <div class="section">
    <h2>Equity Curve</h2>
    <canvas id="equityChart" class="chart"></canvas>
  </div>

  <div class="section">
    <h2>Recent Fills ({{ fill_count }} total)</h2>
    {% if fills %}
    <table>
      <thead><tr>
        <th>Timestamp (UTC)</th>
        <th>Action</th>
        <th class="r">Price</th>
        <th class="r">Base</th>
        <th class="r">Quote $</th>
        <th class="r">Fee $</th>
        <th class="r">Equity After</th>
        <th>Reason</th>
      </tr></thead>
      <tbody>
      {% for f in fills %}
        <tr>
          <td>{{ f.timestamp[:19].replace('T', ' ') }}</td>
          <td class="{{ 'buy' if f.action == 'BUY' else 'sell' }}">{{ f.action }}</td>
          <td class="r">${{ '{:,.2f}'.format(f.price) }}</td>
          <td class="r">{{ '{:.6f}'.format(f.base_size) }}</td>
          <td class="r">${{ '{:,.2f}'.format(f.quote_size) }}</td>
          <td class="r">${{ '{:.2f}'.format(f.fee_usd) }}</td>
          <td class="r">${{ '{:,.2f}'.format(f.equity_after) if f.equity_after else '-' }}</td>
          <td>{{ (f.reason or '')[:80] }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
    {% else %}
    <div class="sub">No fills yet.</div>
    {% endif %}
  </div>

  <div class="section">
    <h2>Errors & Warnings ({{ errors|length }})</h2>
    {% if errors %}
    <table>
      <thead><tr><th>Timestamp</th><th>Severity</th><th>Message</th></tr></thead>
      <tbody>
      {% for e in errors %}
        <tr class="err-row">
          <td>{{ e.timestamp }}</td>
          <td>{{ e.severity }}</td>
          <td><code>{{ e.message[:200] }}</code></td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
    {% else %}
    <div class="sub">No errors logged.</div>
    {% endif %}
  </div>

  <script>
  // Flag as stale if the page is more than 90 seconds old AND we have equity data
  // (the bot should update every hour, but the page is cached locally)
  const refreshTs = new Date("{{ now_iso }}");
  const lastEquityTs = "{{ last_equity_iso or '' }}";
  const staleEl = document.getElementById('stale-warning');
  if (lastEquityTs) {
    const minutesSinceLastCandle = (Date.now() - new Date(lastEquityTs).getTime()) / 60000;
    if (minutesSinceLastCandle > 75) {
      staleEl.textContent = ' ⚠ last candle processed ' + Math.round(minutesSinceLastCandle) + ' min ago';
      staleEl.style.display = 'inline';
    }
  }

  // Fetch equity points from the API and render a simple line chart on canvas
  fetch('/api/equity').then(r => r.json()).then(data => {
    const canvas = document.getElementById('equityChart');
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    ctx.scale(dpr, dpr);
    const W = rect.width, H = rect.height;
    const pad = { left: 60, right: 16, top: 12, bottom: 28 };
    ctx.fillStyle = 'white'; ctx.fillRect(0, 0, W, H);

    if (!data.points || data.points.length === 0) {
      ctx.fillStyle = '#999'; ctx.font = '14px sans-serif';
      ctx.fillText('No equity data yet', pad.left, H/2);
      return;
    }

    const eqs = data.points.map(p => p.equity_usd);
    const minEq = Math.min(...eqs, 100000 * 0.99);
    const maxEq = Math.max(...eqs, 100000 * 1.01);
    const range = maxEq - minEq;
    const iw = W - pad.left - pad.right;
    const ih = H - pad.top - pad.bottom;

    // Axes
    ctx.strokeStyle = '#ccc'; ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.left, pad.top); ctx.lineTo(pad.left, pad.top + ih);
    ctx.lineTo(pad.left + iw, pad.top + ih); ctx.stroke();

    // Y-axis labels
    ctx.fillStyle = '#666'; ctx.font = '11px sans-serif'; ctx.textAlign = 'right';
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + ih * (1 - i/4);
      const val = minEq + range * i/4;
      ctx.fillText('$' + val.toLocaleString(undefined, {maximumFractionDigits: 0}), pad.left - 6, y + 4);
      ctx.strokeStyle = '#f0f0f0';
      ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(pad.left + iw, y); ctx.stroke();
    }

    // Baseline at $100k
    const baseY = pad.top + ih * (1 - (100000 - minEq) / range);
    ctx.strokeStyle = '#bbb'; ctx.setLineDash([4, 3]);
    ctx.beginPath(); ctx.moveTo(pad.left, baseY); ctx.lineTo(pad.left + iw, baseY); ctx.stroke();
    ctx.setLineDash([]);

    // Equity line
    ctx.strokeStyle = '#243F72'; ctx.lineWidth = 2;
    ctx.beginPath();
    data.points.forEach((p, i) => {
      const x = pad.left + iw * (i / Math.max(data.points.length - 1, 1));
      const y = pad.top + ih * (1 - (p.equity_usd - minEq) / range);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Date labels on x-axis (first and last point)
    ctx.fillStyle = '#666'; ctx.textAlign = 'left';
    ctx.fillText(data.points[0].timestamp.slice(5, 16).replace('T', ' '), pad.left, H - 8);
    ctx.textAlign = 'right';
    ctx.fillText(data.points[data.points.length-1].timestamp.slice(5, 16).replace('T', ' '), pad.left + iw, H - 8);
  }).catch(e => console.error('Chart load failed:', e));
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    state = get_state()
    all_state = state.get_all_state()
    fills = state.list_fills(limit=100)
    errors = state.list_errors(limit=20)
    fill_count = state.count_fills()
    last_equity_ts = state.last_equity_timestamp()

    initial_capital = float(all_state.get("initial_capital", 100000))
    cash = float(all_state.get("cash", initial_capital))
    base_size = float(all_state.get("base_size", 0))
    anchor = all_state.get("anchor_price")
    deployed = float(all_state.get("deployed_usd", 0))

    # Use the most recent equity point for "current price"
    equity_points = state.list_equity(limit=5000)
    last_point = equity_points[-1] if equity_points else None
    last_price = float(last_point["price"]) if last_point else 0.0
    base_value = base_size * last_price
    equity = cash + base_value
    pnl = equity - initial_capital
    return_pct = (pnl / initial_capital * 100) if initial_capital else 0

    anchor_display = f"${float(anchor):,.2f}" if anchor else "—"
    max_position = float(os.environ.get("MAX_POSITION_USD", "50000"))

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    return render_template_string(
        INDEX_HTML,
        now=now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        now_iso=now_iso,
        last_equity_iso=last_equity_ts,
        equity=equity,
        pnl=pnl,
        return_pct=return_pct,
        cash=cash,
        base_size=base_size,
        base_value=base_value,
        last_price=last_price,
        anchor_display=anchor_display,
        deployed=deployed,
        max_position=max_position,
        fill_count=fill_count,
        fills=fills,
        errors=errors,
    )


@app.route("/api/equity")
def api_equity():
    state = get_state()
    points = state.list_equity(limit=5000)
    return jsonify({"points": points, "count": len(points)})


@app.route("/api/fills")
def api_fills():
    state = get_state()
    fills = state.list_fills(limit=500)
    return jsonify({"fills": fills, "count": len(fills)})


@app.route("/api/state")
def api_state():
    state = get_state()
    return jsonify(state.get_all_state())


@app.route("/health")
def health():
    """Railway healthcheck endpoint."""
    try:
        state = get_state()
        _ = state.count_fills()  # touch DB
        return jsonify({"status": "ok"}), 200
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=True)
