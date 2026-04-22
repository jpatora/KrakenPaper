"""
Paper trader main loop.

Every hour at candle close, fetch the latest closed candle from Kraken,
run the strategy against in-memory state, simulate the order, log it,
and update persistent state.

Designed to be run continuously (on Railway or locally via `python bot.py`).
Survives restarts by rehydrating state from SQLite.
"""
import os
import time
import signal
import logging
import traceback
from datetime import datetime, timedelta, timezone
from typing import Optional

from kraken_client import KrakenClient, Candle
from state import PaperTraderState
from strategy import DollarGridStrategy, GridConfig


logger = logging.getLogger(__name__)


class PaperTrader:
    """
    Runs the paper trading loop.

    Conventions:
      - Decisions made on the CLOSE of each hourly candle, using that close price.
      - Simulated fill price = the close price (no lookahead, no slippage modeling
        for now — we can add a simple slippage assumption later if desired).
      - Fees applied at Kraken taker rate (0.26%) by default.
    """

    # Engine state keys
    KEY_ENTERED = "entered"
    KEY_ANCHOR = "anchor_price"
    KEY_CASH = "cash"
    KEY_BASE_SIZE = "base_size"
    KEY_DEPLOYED_USD = "deployed_usd"
    KEY_LAST_CANDLE_TS = "last_candle_ts"
    KEY_PREV_PRICE = "previous_price"
    KEY_INITIAL_CAPITAL = "initial_capital"
    KEY_STARTED_AT = "started_at"

    def __init__(
        self,
        db_path: str,
        initial_capital_usd: float,
        product_id: str = "BTC-USD",
        granularity: str = "ONE_HOUR",
        fee_rate: float = 0.0026,      # Kraken taker
        config: Optional[GridConfig] = None,
    ):
        self.state = PaperTraderState(db_path)
        self.kraken = KrakenClient(product_id, granularity)
        self.initial_capital_usd = initial_capital_usd
        self.product_id = product_id
        self.granularity = granularity
        self.fee_rate = fee_rate
        self.config = config or GridConfig()
        self._stopping = False

        # Initialize on first run
        if self.state.get_state(self.KEY_STARTED_AT) is None:
            self._initialize()

    def _initialize(self):
        now = datetime.now(timezone.utc).isoformat()
        self.state.set_state(self.KEY_STARTED_AT, now)
        self.state.set_state(self.KEY_INITIAL_CAPITAL, self.initial_capital_usd)
        self.state.set_state(self.KEY_CASH, self.initial_capital_usd)
        self.state.set_state(self.KEY_BASE_SIZE, 0.0)
        self.state.set_state(self.KEY_DEPLOYED_USD, 0.0)
        self.state.set_state(self.KEY_ENTERED, False)
        self.state.set_state(self.KEY_ANCHOR, None)
        self.state.set_state(self.KEY_LAST_CANDLE_TS, None)
        self.state.set_state(self.KEY_PREV_PRICE, None)
        logger.info(
            f"Initialized paper trader: ${self.initial_capital_usd:,.2f} "
            f"on {self.product_id}, {self.granularity}, fee={self.fee_rate*100:.2f}%"
        )

    def handle_stop(self, signum, frame):
        logger.info(f"Received signal {signum}, stopping after current iteration")
        self._stopping = True

    def _simulate_fill(self, action_kind: str, absolute_usd: float, price: float) -> dict:
        """
        Compute a simulated fill at the given price and size.
        Fees come out of cash for BUY (on top of quote), out of proceeds for SELL.
        """
        if action_kind == "BUY":
            base_size = absolute_usd / price
            quote_size = absolute_usd
            fee_usd = quote_size * self.fee_rate
        elif action_kind == "SELL":
            base_size = absolute_usd / price
            quote_size = absolute_usd
            fee_usd = quote_size * self.fee_rate
        else:
            raise ValueError(f"Invalid action kind: {action_kind}")

        return {
            "action": action_kind,
            "price": price,
            "base_size": base_size,
            "quote_size": quote_size,
            "fee_usd": fee_usd,
        }

    def _process_candle(self, candle: Candle):
        """Run one decision cycle on a fully-closed candle."""
        # Skip if we've already processed this exact candle
        last_ts = self.state.get_state(self.KEY_LAST_CANDLE_TS)
        if last_ts == candle.iso:
            logger.debug(f"Candle {candle.iso} already processed, skipping")
            return

        # Load state
        entered = self.state.get_state(self.KEY_ENTERED, False)
        anchor = self.state.get_state(self.KEY_ANCHOR)
        cash = float(self.state.get_state(self.KEY_CASH, 0.0))
        base_size = float(self.state.get_state(self.KEY_BASE_SIZE, 0.0))
        deployed_usd = float(self.state.get_state(self.KEY_DEPLOYED_USD, 0.0))
        prev_price = self.state.get_state(self.KEY_PREV_PRICE)

        price = candle.close

        # Strategy decision
        strat = DollarGridStrategy(self.config)
        action = strat.decide(
            current_price=price,
            previous_price=prev_price,
            entered=entered,
            anchor_price=anchor,
            base_size=base_size,
            cash=cash,
            deployed_usd=deployed_usd,
        )

        logger.info(
            f"[{candle.iso}] price=${price:,.2f} anchor={anchor} "
            f"cash=${cash:,.2f} base={base_size:.6f} deployed=${deployed_usd:,.2f} "
            f"→ {action.kind} {action.reason[:80] if action.reason else ''}"
        )

        # Apply action
        anchor_before = anchor
        if action.kind in ("BUY", "SELL"):
            fill = self._simulate_fill(action.kind, action.absolute_usd, price)
            if action.kind == "BUY":
                cash -= (fill["quote_size"] + fill["fee_usd"])
                base_size += fill["base_size"]
                deployed_usd += fill["quote_size"]
                if not entered:
                    entered = True
                anchor = price
            elif action.kind == "SELL":
                cash += (fill["quote_size"] - fill["fee_usd"])
                base_size -= fill["base_size"]
                anchor = price

            equity = cash + base_size * price
            fill_record = {
                "timestamp": candle.iso,
                "action": fill["action"],
                "price": fill["price"],
                "base_size": fill["base_size"],
                "quote_size": fill["quote_size"],
                "fee_usd": fill["fee_usd"],
                "reason": action.reason,
                "anchor_before": anchor_before,
                "anchor_after": anchor,
                "cash_after": cash,
                "base_after": base_size,
                "equity_after": equity,
            }
            self.state.record_fill(fill_record)
            logger.info(
                f"  -> simulated {action.kind}: "
                f"base={fill['base_size']:.6f} @ ${price:,.2f} = ${fill['quote_size']:,.2f}, "
                f"fee ${fill['fee_usd']:.2f}, new cash ${cash:,.2f}, "
                f"new base {base_size:.6f}, equity ${equity:,.2f}"
            )

        # Record equity snapshot (every candle, trade or not)
        equity = cash + base_size * price
        base_value = base_size * price
        self.state.record_equity({
            "timestamp": candle.iso,
            "price": price,
            "cash": cash,
            "base_size": base_size,
            "base_value_usd": base_value,
            "equity_usd": equity,
            "anchor": anchor,
        })

        # Persist new state
        self.state.set_state(self.KEY_ENTERED, entered)
        self.state.set_state(self.KEY_ANCHOR, anchor)
        self.state.set_state(self.KEY_CASH, cash)
        self.state.set_state(self.KEY_BASE_SIZE, base_size)
        self.state.set_state(self.KEY_DEPLOYED_USD, deployed_usd)
        self.state.set_state(self.KEY_LAST_CANDLE_TS, candle.iso)
        self.state.set_state(self.KEY_PREV_PRICE, price)

    def _catch_up_on_missed_candles(self):
        """
        On startup, fetch recent candles and process any we haven't seen yet.
        This handles bot restarts gracefully.

        First-run behavior: if no previous candle has been seen, we only
        process the most recent CLOSED candle — we do NOT replay 30 days of
        Kraken history. The paper trader starts "now", not "a month ago".
        """
        last_ts = self.state.get_state(self.KEY_LAST_CANDLE_TS)
        try:
            candles = self.kraken.fetch_candles()
        except Exception as e:
            logger.error(f"Startup catch-up failed: {e}")
            self.state.record_error("ERROR", f"Startup catch-up failed: {e}", traceback.format_exc())
            return

        if last_ts is None:
            # Fresh start: process only the most recent closed candle, not history
            if candles:
                latest = candles[-1]
                logger.info(
                    f"Fresh start: processing only the most recent closed candle "
                    f"({latest.iso} @ ${latest.close:,.2f}). Historical candles NOT replayed."
                )
                self._process_candle(latest)
            else:
                logger.info("No candles available from Kraken at startup")
            return

        # Normal restart: process candles newer than what we've seen
        new_candles = [c for c in candles if c.iso > last_ts]
        if not new_candles:
            logger.info("No new candles to catch up on")
            return
        logger.info(f"Catching up on {len(new_candles)} candle(s) since last run")
        for c in new_candles:
            self._process_candle(c)

    def run(self, poll_interval_sec: int = 60):
        """
        Main loop. Polls Kraken every poll_interval_sec for the latest candle.
        Only processes newly-closed candles (dedup via last_candle_ts state).
        """
        # Signal handlers only work on the main thread. When running inside
        # gunicorn as a background thread (app.py), skip them — gunicorn's
        # own signal handling will cleanly terminate the process, and our
        # thread is a daemon so it dies with it.
        import threading as _threading
        if _threading.current_thread() is _threading.main_thread():
            signal.signal(signal.SIGTERM, self.handle_stop)
            signal.signal(signal.SIGINT, self.handle_stop)
        else:
            logger.info("Running as background thread — skipping signal handler setup")

        logger.info("=" * 60)
        logger.info(f"Paper trader starting up")
        logger.info(f"  Product: {self.product_id}")
        logger.info(f"  Granularity: {self.granularity}")
        logger.info(f"  Initial capital: ${self.initial_capital_usd:,.2f}")
        logger.info(f"  Fee rate: {self.fee_rate*100:.3f}%")
        logger.info(f"  Config: {self.config}")
        logger.info("=" * 60)

        # Catch up on any candles we missed during downtime
        self._catch_up_on_missed_candles()

        # Main polling loop
        while not self._stopping:
            try:
                candle = self.kraken.fetch_latest_closed_candle()
                if candle is not None:
                    self._process_candle(candle)
            except Exception as e:
                logger.exception("Error in main loop")
                self.state.record_error("ERROR", str(e), traceback.format_exc())

            # Sleep until next poll (in small chunks so we exit quickly on SIGTERM)
            for _ in range(poll_interval_sec):
                if self._stopping:
                    break
                time.sleep(1)

        logger.info("Paper trader stopped cleanly")


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    db_path = os.environ.get("PAPER_TRADER_DB", "./paper_trader.db")
    poll_interval = int(os.environ.get("POLL_INTERVAL_SEC", "60"))
    initial_capital = float(os.environ.get("INITIAL_CAPITAL_USD", "100000"))

    # Config from env (with the config we agreed on as defaults)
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
    trader.run(poll_interval_sec=poll_interval)


if __name__ == "__main__":
    main()
