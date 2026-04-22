"""
Kraken market data client.

Uses Kraken's public REST API (no authentication required) to fetch
OHLC candle data for the paper trader. Kraken calls BTC/USD as XBTUSD
or XXBTZUSD depending on endpoint; for OHLC the pair name is XBTUSD.

Kraken API docs: https://docs.kraken.com/rest/#tag/Market-Data
"""
import time
import logging
from typing import Optional
from dataclasses import dataclass
from datetime import datetime, timezone

import requests


logger = logging.getLogger(__name__)


# Kraken's interval values are in minutes
GRANULARITY_TO_MINUTES = {
    "ONE_MINUTE": 1,
    "FIVE_MINUTE": 5,
    "FIFTEEN_MINUTE": 15,
    "ONE_HOUR": 60,
    "FOUR_HOUR": 240,
    "ONE_DAY": 1440,
}

# Kraken's canonical pair names. We map from "BTC-USD" to Kraken's format.
PAIR_MAP = {
    "BTC-USD": "XBTUSD",
    "ETH-USD": "ETHUSD",
    "SOL-USD": "SOLUSD",
}


@dataclass
class Candle:
    """A single OHLC candle."""
    timestamp: datetime   # UTC
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def iso(self) -> str:
        return self.timestamp.isoformat()

    def __repr__(self) -> str:
        return f"Candle({self.iso} close={self.close:.2f})"


class KrakenClient:
    """Minimal Kraken public-API client for candle data."""

    BASE_URL = "https://api.kraken.com/0/public"
    TIMEOUT_SEC = 15
    RETRY_MAX = 3
    RETRY_BACKOFF_SEC = 2

    def __init__(self, product_id: str = "BTC-USD", granularity: str = "ONE_HOUR"):
        if product_id not in PAIR_MAP:
            raise ValueError(
                f"Unsupported product_id: {product_id}. "
                f"Supported: {list(PAIR_MAP.keys())}"
            )
        if granularity not in GRANULARITY_TO_MINUTES:
            raise ValueError(
                f"Unsupported granularity: {granularity}. "
                f"Supported: {list(GRANULARITY_TO_MINUTES.keys())}"
            )
        self.product_id = product_id
        self.kraken_pair = PAIR_MAP[product_id]
        self.granularity = granularity
        self.interval_minutes = GRANULARITY_TO_MINUTES[granularity]
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "paper-trader/1.0"})

    def fetch_candles(self, since_ts: Optional[int] = None) -> list[Candle]:
        """
        Fetch candles. If since_ts is provided (unix seconds), returns
        candles with timestamp > since_ts. Otherwise returns the most
        recent ~720 candles (Kraken's default).

        Note: Kraken's OHLC endpoint returns the most recent candle as the
        *currently-forming* candle (not yet closed). We filter out any
        candle whose timestamp is within the last `interval_minutes`.
        """
        url = f"{self.BASE_URL}/OHLC"
        params = {
            "pair": self.kraken_pair,
            "interval": self.interval_minutes,
        }
        if since_ts is not None:
            params["since"] = since_ts

        last_err = None
        for attempt in range(1, self.RETRY_MAX + 1):
            try:
                resp = self.session.get(url, params=params, timeout=self.TIMEOUT_SEC)
                resp.raise_for_status()
                data = resp.json()
                if data.get("error"):
                    raise RuntimeError(f"Kraken API error: {data['error']}")
                result = data.get("result", {})
                # The result has keys for each pair (possibly canonical form like "XXBTZUSD")
                # plus a "last" field. Extract the pair data.
                pair_data = None
                for key, value in result.items():
                    if key == "last":
                        continue
                    pair_data = value
                    break
                if pair_data is None:
                    raise RuntimeError(f"Kraken returned no pair data: {result}")

                # Each entry: [time, open, high, low, close, vwap, volume, count]
                candles = []
                now_ts = int(time.time())
                # Drop any candle whose close is less than interval_minutes old
                # (it's still forming). Kraken's "time" is the candle OPEN time.
                min_close_age_sec = 0  # Include the most recently-closed candle
                for row in pair_data:
                    ts = int(row[0])
                    close_time = ts + self.interval_minutes * 60
                    if close_time > now_ts - min_close_age_sec:
                        # Still forming — skip
                        continue
                    candles.append(Candle(
                        timestamp=datetime.fromtimestamp(ts, tz=timezone.utc),
                        open=float(row[1]),
                        high=float(row[2]),
                        low=float(row[3]),
                        close=float(row[4]),
                        volume=float(row[6]),
                    ))
                return candles

            except (requests.RequestException, RuntimeError, ValueError) as e:
                last_err = e
                logger.warning(f"Kraken fetch attempt {attempt} failed: {e}")
                if attempt < self.RETRY_MAX:
                    time.sleep(self.RETRY_BACKOFF_SEC * attempt)
                continue

        raise RuntimeError(f"Kraken fetch failed after {self.RETRY_MAX} attempts: {last_err}")

    def fetch_latest_closed_candle(self) -> Optional[Candle]:
        """Convenience: return the most recent fully-closed candle, or None."""
        candles = self.fetch_candles()
        return candles[-1] if candles else None


if __name__ == "__main__":
    # Quick connectivity test
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    client = KrakenClient("BTC-USD", "ONE_HOUR")
    print(f"Fetching latest BTC-USD hourly candles from Kraken...")
    candles = client.fetch_candles()
    print(f"Got {len(candles)} candles")
    if candles:
        print(f"Most recent 3:")
        for c in candles[-3:]:
            print(f"  {c.iso}  O={c.open:.2f}  H={c.high:.2f}  L={c.low:.2f}  C={c.close:.2f}")
