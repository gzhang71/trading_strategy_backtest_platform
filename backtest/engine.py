from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd

from backtest.portfolio import Portfolio
from backtest.strategy import BaseStrategy, Signal
from config.settings import COMMISSION_RATE, INITIAL_CAPITAL


class BacktestEngine:
    """
    Feeds OHLCV bars one at a time to a strategy, executes returned signals,
    and tracks the portfolio equity curve.
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        initial_capital: float = INITIAL_CAPITAL,
        commission_rate: float = COMMISSION_RATE,
    ):
        self.strategy = strategy
        self.portfolio = Portfolio(initial_capital, commission_rate)
        self.signals_log: list[dict] = []

    def run(self, data: pd.DataFrame) -> dict:
        """
        Execute the backtest.

        Parameters
        ----------
        data : pd.DataFrame
            OHLCV DataFrame indexed by timestamp (datetime).
            Required columns: open, high, low, close, volume.

        Returns
        -------
        dict with keys: metrics, equity_curve, trades, signals, price_data
        """
        if data.empty:
            raise ValueError("Price data is empty — nothing to backtest.")

        data = data.copy().sort_index()
        self.strategy.on_start(data, self.portfolio.cash)

        for i in range(len(data)):
            timestamp: datetime = data.index[i]
            current_bar: pd.Series = data.iloc[i]
            historical: pd.DataFrame = data.iloc[: i + 1]

            portfolio_value = self._estimate_portfolio_value(current_bar)

            signals: list[Signal] = self.strategy.on_bar(
                timestamp=timestamp,
                current_bar=current_bar,
                historical_data=historical,
                portfolio_value=portfolio_value,
                positions=dict(self.portfolio.positions),
            )

            for signal in signals:
                # Allow strategies to directly adjust cash (e.g. deducting option premiums)
                if "adjust_cash" in signal.metadata:
                    self.portfolio.adjust_cash(signal.metadata["adjust_cash"])

                if signal.action == "HOLD":
                    continue

                fill_price = self._resolve_fill_price(signal, current_bar)
                if fill_price is None:
                    continue
                trade = self.portfolio.execute_signal(signal, fill_price)
                if trade:
                    self.signals_log.append(
                        {
                            "timestamp": timestamp,
                            "ticker": signal.ticker,
                            "action": signal.action,
                            "quantity": signal.quantity,
                            "fill_price": fill_price,
                            "asset_type": signal.asset_type,
                        }
                    )

            # Options or other non-stock P&L from the strategy
            supplemental = self.strategy.get_supplemental_equity(current_bar, timestamp)

            self.portfolio.mark_to_market(
                prices={pos.ticker: current_bar["close"] for pos in self.portfolio.positions.values()},
                timestamp=timestamp,
                supplemental_equity=supplemental,
            )

        # Liquidate remaining positions at last bar close
        last_bar = data.iloc[-1]
        last_ts: datetime = data.index[-1]
        for key, pos in list(self.portfolio.positions.items()):
            if pos.quantity > 0:
                self.portfolio.execute_signal(
                    Signal(
                        timestamp=last_ts,
                        ticker=pos.ticker,
                        action="SELL",
                        quantity=pos.quantity,
                        asset_type=pos.asset_type,
                    ),
                    fill_price=last_bar["close"],
                )

        self.strategy.on_end(self.portfolio.cash, dict(self.portfolio.positions))

        metrics_result = self.portfolio.get_metrics_result()
        return {
            "metrics": metrics_result.to_dict(),
            "metrics_result": metrics_result,
            "equity_curve": self.portfolio.get_equity_df(),
            "trades": self.portfolio.trades,
            "signals": self.signals_log,
            "price_data": data,
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _estimate_portfolio_value(self, bar: pd.Series) -> float:
        position_value = sum(
            pos.quantity * bar["close"] for pos in self.portfolio.positions.values()
        )
        return self.portfolio.cash + position_value

    def _resolve_fill_price(
        self, signal: Signal, bar: pd.Series
    ) -> Optional[float]:
        if signal.order_type == "MARKET":
            return float(bar["close"])
        if signal.order_type == "LIMIT" and signal.limit_price is not None:
            lp = signal.limit_price
            if signal.action == "BUY" and bar["low"] <= lp:
                return lp
            if signal.action == "SELL" and bar["high"] >= lp:
                return lp
        return None
