# Railway Setup Guide

Step-by-step for deploying the paper trader to Railway as a SINGLE service
that runs both the bot (in a background thread) and the dashboard (Flask
web app). One service, one volume — works within Railway's volume-per-service
limitation.

## Why single service

Railway does not support attaching one volume to two services. The bot needs
to write SQLite state, and the dashboard needs to read it. Running both as
threads in one process means they share the filesystem naturally.

Tradeoff: if one crashes the container, both restart. For our use case
(paper trader that writes every hour, read-only dashboard) this is fine.
Railway's `restartPolicy: ON_FAILURE` handles recovery.

## Prerequisites

- Your paper_trader code is pushed to GitHub
- You have a Railway account (Hobby tier $5/mo is plenty)

## 0. Git setup (if you haven't already)

From inside your paper_trader folder (PowerShell, venv optional):

```
git init
git add .
git commit -m "Initial paper trader"
```

Create a new **private** repo on github.com called `paper-trader`. Then:

```
git remote add origin https://github.com/<your-username>/paper-trader.git
git branch -M main
git push -u origin main
```

Or use GitHub Desktop: File → Add local repository → point at the folder →
Publish repository → keep private.

**Verify on github.com** that 12 files are visible: `bot.py`, `dashboard.py`,
`app.py`, `kraken_client.py`, `state.py`, `strategy.py`, `Procfile`,
`railway.json`, `runtime.txt`, `requirements.txt`, `README.md`,
`RAILWAY_SETUP.md`, `.gitignore`. (The `.gitignore` may be hidden in some
views — that's fine.)

**Important:** make sure `paper_trader.db` is NOT in the repo. The
`.gitignore` file should prevent it from being committed. If you see it on
github, remove it (`git rm paper_trader.db`, commit, push) — you don't want
your local test state ending up on Railway.

## 1. Create the Railway project

1. Go to **railway.app** → **New Project** → **Deploy from GitHub Repo**
2. Select your `paper-trader` repo
3. Railway starts building automatically. Let the first build run — it will
   likely fail the healthcheck (because the volume isn't attached yet and
   we haven't set env vars). That's fine, we'll fix it in the next steps.

## 2. Attach a persistent volume

1. Click into the service → **Settings** → **Volumes**
2. Click **+ New Volume**
3. **Name:** `paper-trader-data`
4. **Mount path:** `/app/data`
5. **Size:** 1 GB (way more than needed; SQLite file will be <10 MB after
   2 weeks)
6. Click **Add**

## 3. Set environment variables

In the service → **Variables** → click **RAW Editor** for fast bulk add:

```
PAPER_TRADER_DB=/app/data/paper_trader.db
INITIAL_CAPITAL_USD=100000
INITIAL_BUY_USD=10000
BUY_STEP_USD=2000
SELL_STEP_USD=1000
BUY_SLICE_USD=5000
SELL_SLICE_USD=500
MAX_POSITION_USD=50000
INITIAL_DROP_PCT=0.0
POLL_INTERVAL_SEC=60
RAILWAY_RUN_UID=0
```

The `RAILWAY_RUN_UID=0` lets the container write to the volume as root (some
Docker images default to a non-root user and can't write to volumes; this
prevents permission issues).

Click **Update Variables**. Railway will trigger a redeploy automatically.

## 4. Generate a public domain for the dashboard

1. Settings → **Networking**
2. Click **Generate Domain**
3. Railway gives you something like `paper-trader-production-XXXX.up.railway.app`
4. Bookmark it — this is where you'll check on the bot

## 5. Verify deployment

1. Watch the **Deploy Logs** tab. You should see:

   ```
   Starting gunicorn 21.2.0
   Listening at: http://0.0.0.0:8080
   Bot background thread started: paper-trader-bot
   Paper trader starting up
   Product: BTC-USD
   Initial capital: $100,000.00
   Fresh start: processing only the most recent closed candle
     (2026-XX-XXT... @ $XX,XXX.XX). Historical candles NOT replayed.
   BUY Initial entry (immediate): $10,000 at XXXXX.XX
   simulated BUY: base=0.XXXXXX @ $XX,XXX.XX = $10,000.00, fee $26.00...
   ```

2. Visit the dashboard URL in a browser. You should see:
   - Equity card showing ~$99,974 (starting $100k minus $26 initial fee)
   - BTC Held showing ~0.1XXXXX
   - Fills table with the initial BUY
   - Equity Curve canvas (sparse for first hour, grows over time)

3. If the healthcheck is passing (green status in Railway), you're done.

## 6. Stop the local bot

Only after Railway's bot has logged at least one candle decision, stop your
local bot (Ctrl+C in the PowerShell window where `python bot.py` is running).

From this point forward, Railway is the source of truth. You can close
PowerShell and reboot your laptop without affecting the paper trade.

## 7. Monitor

Visit the dashboard URL periodically. The page refreshes on reload — there's
a "Refresh" button near the top. A "stale" warning appears if the most
recent candle is more than 75 minutes old (indicating the bot might be stuck).

Every hour, a new equity point is added. Every buy/sell trigger adds a fill.
Over 13 days you should see steady hourly data with occasional trades.

## Common issues

**"Application failed to respond" on the dashboard URL:** The gunicorn
process crashed. Check Deploy Logs for a Python traceback. Most common cause
is a syntax error or missing env var.

**Bot isn't processing candles (fills table stays at 1):** The bot thread
probably crashed silently. Railway Deploy Logs should show a traceback from
the `paper-trader-bot` thread name. Paste it here and I'll debug.

**Dashboard shows empty data after a redeploy:** The volume isn't
persisting. Verify in Settings → Volumes that `paper-trader-data` is
attached at `/app/data`, and that `PAPER_TRADER_DB=/app/data/paper_trader.db`
exactly matches.

**Healthcheck fails on deploy but logs look clean:** Might be a cold-start
timing issue — healthcheck hits `/health` before gunicorn is fully booted.
The `railway.json` sets a 60-second healthcheck timeout which should be
plenty, but if you see this, increase `healthcheckTimeout` to 120.

**"database is locked" errors:** SQLite write contention. Shouldn't happen
with our setup (only one writer, the bot thread), but if you see this,
it usually means the dashboard is accidentally writing. The WAL journal
mode in state.py should prevent this issue under normal conditions.

## Architecture summary

```
Railway service (one container)
├── gunicorn (single worker, 4 threads)
│   └── app.py
│       ├── Flask dashboard (main thread, serves HTTP)
│       └── PaperTrader.run() (background daemon thread)
│           ├── Polls Kraken every 60s
│           └── Writes to /app/data/paper_trader.db
└── Volume: /app/data → paper_trader.db (persistent across deploys)
```

Memory use: well under 100 MB. CPU: idle most of the time, brief spike
every hour when a new candle is processed. Well within Hobby tier limits.
