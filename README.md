# Paper Trader

Runs a simulated Dollar Grid strategy against live Kraken BTC-USD prices.
No real orders. Tracks notional equity, simulated fills, and errors in SQLite.

## Files

- `kraken_client.py` — Kraken public-API client for OHLC candles
- `state.py` — SQLite-backed persistent state
- `strategy.py` — Dollar Grid strategy (standalone)
- `bot.py` — main loop; runs the simulated trader
- `dashboard.py` — Flask read-only dashboard
- `Procfile` — Railway process definitions (worker + web)
- `requirements.txt` — Python deps
- `runtime.txt` — Python version pin
- `railway.json` — Railway deployment config
- `.gitignore` — don't commit the SQLite DB

## Run locally

```
python -m venv venv
venv\Scripts\activate  # Windows
pip install -r requirements.txt

# Run the bot
python bot.py

# In a separate terminal, run the dashboard
python dashboard.py     # then visit http://localhost:5000
```

## Deploy to Railway

1. Push this repo to GitHub.
2. Create a new Railway project from the GitHub repo.
3. In the Railway project, you'll get ONE service by default. Split into two services (bot + dashboard) — see RAILWAY_SETUP.md for steps.
4. Create a volume, mount at `/app/data`.
5. Set env vars (see list below).
6. Deploy.

## Environment Variables

| Variable | Default | Meaning |
|---|---|---|
| `PAPER_TRADER_DB` | `./paper_trader.db` | Path to SQLite file. On Railway: `/app/data/paper_trader.db` |
| `INITIAL_CAPITAL_USD` | `100000` | Notional starting cash |
| `INITIAL_BUY_USD` | `10000` | First buy size |
| `BUY_STEP_USD` | `2000` | Price drop that triggers buy |
| `SELL_STEP_USD` | `1000` | Price rise that triggers sell |
| `BUY_SLICE_USD` | `5000` | Dollars per buy |
| `SELL_SLICE_USD` | `500` | Dollars per sell |
| `MAX_POSITION_USD` | `50000` | Hard cap on deployed capital |
| `INITIAL_DROP_PCT` | `0.0` | 0 = immediate entry |
| `POLL_INTERVAL_SEC` | `60` | How often to poll Kraken |
| `PORT` | (Railway sets) | Dashboard web port |

## Dashboard endpoints

- `/` — main UI with equity cards, curve chart, fills table, error log
- `/api/equity` — equity points as JSON
- `/api/fills` — fills as JSON
- `/api/state` — current bot state as JSON
- `/health` — Railway healthcheck (returns 200 if DB is accessible)
