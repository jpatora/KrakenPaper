"""
Dollar Grid strategy for paper trader.

Standalone version of the backtest strategy — takes a price and current
state, returns an action (BUY / SELL / HOLD) with absolute USD size.

Deliberately minimal: no dependencies on the backtest app. The core logic
mirrors bot/strategy/dollar_grid.py in the backtest repo.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class Action:
    kind: str             # "BUY" | "SELL" | "HOLD"
    absolute_usd: float = 0.0
    reason: str = ""


@dataclass
class GridConfig:
    initial_buy_usd: float = 10000.0
    buy_step_usd: float = 2000.0
    sell_step_usd: float = 1000.0
    buy_slice_usd: float = 5000.0
    sell_slice_usd: float = 500.0
    max_position_usd: float = 50000.0  # hard cap on cumulative deployed $
    initial_drop_pct: float = 0.0      # 0 = immediate entry; else % drop trigger

    def validate(self):
        for name in ("initial_buy_usd", "buy_step_usd", "sell_step_usd",
                     "buy_slice_usd", "sell_slice_usd", "max_position_usd"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be > 0")
        if self.initial_drop_pct < 0:
            raise ValueError("initial_drop_pct must be >= 0")


class DollarGridStrategy:
    """
    Pure function over state. The caller tracks:
      - entered (bool): has the initial buy happened?
      - anchor_price (float): price of the most recent trade
      - base_size (float): current position size
      - cash (float): available cash
      - deployed_usd (float): cumulative buy-side notional (to enforce max_position)
    """

    def __init__(self, config: GridConfig):
        config.validate()
        self.config = config

    def decide(
        self,
        current_price: float,
        previous_price: Optional[float],
        entered: bool,
        anchor_price: Optional[float],
        base_size: float,
        cash: float,
        deployed_usd: float,
    ) -> Action:
        c = self.config

        # --- Initial entry ---
        if not entered:
            if c.initial_drop_pct == 0:
                return Action(
                    kind="BUY",
                    absolute_usd=c.initial_buy_usd,
                    reason=(
                        f"Initial entry (immediate): ${c.initial_buy_usd:,.0f} "
                        f"at {current_price:.2f}"
                    ),
                )
            # Delayed entry: wait for drop from previous observed price
            if previous_price is None:
                return Action(kind="HOLD", reason="Waiting for first price observation")
            pct_change = (current_price - previous_price) / previous_price * 100
            if pct_change <= -c.initial_drop_pct:
                return Action(
                    kind="BUY",
                    absolute_usd=c.initial_buy_usd,
                    reason=(
                        f"Initial entry: {pct_change:.2f}% drop from {previous_price:.2f} "
                        f"to {current_price:.2f}"
                    ),
                )
            return Action(kind="HOLD", reason=f"Watching for initial drop (Δ={pct_change:+.2f}%)")

        # --- Grid active ---
        if anchor_price is None:
            # Shouldn't happen; defensive
            return Action(kind="HOLD", reason="No anchor set")

        price_diff = current_price - anchor_price

        # SELL trigger
        if price_diff >= c.sell_step_usd and base_size > 0:
            # Don't try to sell more base than we have
            requested_usd = c.sell_slice_usd
            max_sellable_usd = base_size * current_price
            if requested_usd > max_sellable_usd:
                requested_usd = max_sellable_usd
            if requested_usd <= 0.01:
                return Action(kind="HOLD", reason="Position too small to sell")
            return Action(
                kind="SELL",
                absolute_usd=requested_usd,
                reason=(
                    f"Grid sell: price {current_price:.2f} is ${price_diff:+.2f} "
                    f"above anchor {anchor_price:.2f} (sell step ${c.sell_step_usd:.0f}) "
                    f"— selling ${requested_usd:.2f} worth"
                ),
            )

        # BUY trigger
        if price_diff <= -c.buy_step_usd:
            # Check max_position cap
            remaining_room = c.max_position_usd - deployed_usd
            if remaining_room <= 0:
                return Action(
                    kind="HOLD",
                    reason=(
                        f"Buy triggered but max_position ${c.max_position_usd:,.0f} "
                        f"reached (deployed ${deployed_usd:,.2f})"
                    ),
                )
            requested_usd = min(c.buy_slice_usd, remaining_room)
            # Also check cash availability (with fee headroom ~1%)
            max_affordable = cash / 1.01
            if requested_usd > max_affordable:
                requested_usd = max_affordable
            if requested_usd <= 0.01:
                return Action(
                    kind="HOLD",
                    reason=f"Buy triggered but insufficient cash (${cash:.2f})",
                )
            return Action(
                kind="BUY",
                absolute_usd=requested_usd,
                reason=(
                    f"Grid buy: price {current_price:.2f} is ${price_diff:+.2f} "
                    f"below anchor {anchor_price:.2f} (buy step ${c.buy_step_usd:.0f}) "
                    f"— buying ${requested_usd:.2f} worth"
                ),
            )

        return Action(
            kind="HOLD",
            reason=(
                f"Holding: price {current_price:.2f}, anchor {anchor_price:.2f}, "
                f"diff ${price_diff:+.2f}"
            ),
        )
