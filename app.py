"""
Unified entrypoint for Railway deployment.

Runs the bot polling loop in a background thread and the Flask dashboard
in the main thread. One process, one container, one volume — works within
Railway's volume-per-service limitation.

Start:  gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 app:app
Local:  python app.py
"""
import os
import logging
import threading

from bot import PaperTrader
from strategy import GridConfig
from dashboard import app  # Flask app


logger = logging.getLogger(__name__)


def _start_bot_thread():
    """Start the paper trader in a background daemon thread."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    db_path = os.environ.get("PAPER_TRADER_DB", "./paper_trader.db")
    poll_interval = int(os.environ.get("POLL_INTERVAL_SEC", "60"))
    initial_capital = float(os.environ.get("INITIAL_CAPITAL_USD", "100000"))

    config = GridConfig(
        initial_buy_usd=float(os.environ.get("INITIAL_BUY_USD", "10000")),
        buy_step_usd=float(os.environ.get("BUY_STEP_USD", "2000")),
        sell_step_usd=float(os.environ.get("SELL_STEP_USD", "1000")),
        buy_slice_usd=float(os.environ.get("BUY_SLICE_USD", "5000")),
        sell_slice_usd=float(os.environ.get("SELL_SLICE_USD", "500")),
        max_position_usd=float(os.environ.get("MAX_POSITION_USD", "50000")),
        initial_drop_pct=float(os.environ.get("INITIAL_DROP_PCT", "0.0")),
    )

    trader = PaperTrader(
        db_path=db_path,
        initial_capital_usd=initial_capital,
        config=config,
    )

    def run():
        try:
            trader.run(poll_interval_sec=poll_interval)
        except Exception:
            logger.exception("Bot thread crashed")

    t = threading.Thread(target=run, daemon=True, name="paper-trader-bot")
    t.start()
    logger.info(f"Bot background thread started: {t.name}")
    return t


# Start the bot thread at module import time so gunicorn's worker also boots it
_bot_thread = _start_bot_thread()


if __name__ == "__main__":
    # Local dev: run Flask directly (gunicorn handles this in production)
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
