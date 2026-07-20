"""
Bollinger Band mean-reversion strategy.

Entry  : BUY when hourly close crosses below the lower band (oversold).
Exit   : SELL when hourly close crosses above the upper band (overbought),
         or when a trailing stop is hit.

Bands  : SMA(window) ± num_std * rolling_std(window)
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from backtest.strategy import BaseStrategy, Signal


class BollingerBandStrategy(BaseStrategy):
    """
    Parameters
    ----------
    window          : lookback period for SMA + std dev (default 20)
    num_std         : band width in standard deviations (default 2.0)
    position_size_pct : fraction of portfolio to deploy per trade (default 0.95)
    stop_loss_pct   : optional trailing stop as % below avg cost (default None)
    """

    def __init__(self, params: dict = None):
        super().__init__(params)
        self.window: int = self.params.get("window", 20)
        self.num_std: float = self.params.get("num_std", 2.0)
        self.position_size_pct: float = self.params.get("position_size_pct", 0.95)
        self.stop_loss_pct: float | None = self.params.get("stop_loss_pct", None)
        self.ticker: str = self.params.get("ticker", "")

        self._in_position: bool = False
        self._entry_price: float = 0.0
        self._highest_price: float = 0.0

        # Expose bands per bar so the report can overlay them
        self.band_history: list[dict] = []

    def on_start(self, data: pd.DataFrame, portfolio_value: float) -> None:
        self._in_position = False
        self._entry_price = 0.0
        self._highest_price = 0.0
        self.band_history = []

    def on_bar(
        self,
        timestamp: datetime,
        current_bar: pd.Series,
        historical_data: pd.DataFrame,
        portfolio_value: float,
        positions: dict,
    ) -> list[Signal]:
        if len(historical_data) < self.window:
            return []

        close = current_bar["close"]
        closes = historical_data["close"]

        sma = closes.rolling(self.window).mean().iloc[-1]
        std = closes.rolling(self.window).std().iloc[-1]
        upper = sma + self.num_std * std
        lower = sma - self.num_std * std

        self.band_history.append(
            {"timestamp": timestamp, "sma": sma, "upper": upper, "lower": lower}
        )

        signals: list[Signal] = []

        if not self._in_position:
            if close < lower:
                qty = int(portfolio_value * self.position_size_pct / close)
                if qty > 0:
                    signals.append(
                        Signal(
                            timestamp=timestamp,
                            ticker=self.ticker,
                            action="BUY",
                            quantity=qty,
                            metadata={"reason": "price_below_lower_band", "lower": lower},
                        )
                    )
                    self._in_position = True
                    self._entry_price = close
                    self._highest_price = close
        else:
            self._highest_price = max(self._highest_price, close)
            sell = False
            reason = ""

            if close > upper:
                sell = True
                reason = "price_above_upper_band"
            elif self.stop_loss_pct and close < self._highest_price * (
                1 - self.stop_loss_pct
            ):
                sell = True
                reason = "stop_loss"

            if sell:
                position = positions.get(self.ticker)
                held_qty = (
                    getattr(position, "quantity", position)
                    if position is not None
                    else 0
                )
                if held_qty > 0:
                    signals.append(
                        Signal(
                            timestamp=timestamp,
                            ticker=self.ticker,
                            action="SELL",
                            quantity=held_qty,
                            metadata={"reason": reason, "upper": upper},
                        )
                    )
                self._in_position = False

        return signals

    def get_band_df(self) -> pd.DataFrame:
        if not self.band_history:
            return pd.DataFrame()
        return pd.DataFrame(self.band_history).set_index("timestamp")

    def reconcile_positions(self, positions: dict) -> None:
        position = positions.get(self.ticker)
        quantity = (
            getattr(position, "quantity", position)
            if position is not None
            else 0
        )
        self._in_position = quantity > 0
        if self._in_position:
            self._entry_price = float(getattr(position, "avg_cost", 0.0))
            self._highest_price = self._entry_price
