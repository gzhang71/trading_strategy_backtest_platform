from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

import pandas as pd

from backtest.portfolio import Portfolio
from backtest.strategy import Signal
from metrics.calculator import MetricsCalculator


class BaseMultiAssetStrategy(ABC):
    @abstractmethod
    def on_bars(
        self,
        timestamp: datetime,
        current_bars: dict[str, pd.Series],
        history: dict[str, pd.DataFrame],
        portfolio_value: float,
        positions: dict,
    ) -> list[Signal]:
        """Return signals after observing all symbols at a timestamp."""


class MultiAssetBacktestEngine:
    """Synchronized next-open simulator for cross-sectional strategies."""

    def __init__(
        self,
        strategy: BaseMultiAssetStrategy,
        initial_capital: float = 100_000,
        commission_rate: float = 0.001,
    ):
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.commission_rate = commission_rate

    def run(self, datasets: dict[str, pd.DataFrame]) -> dict:
        if not datasets:
            raise ValueError("At least one symbol dataset is required")
        common = None
        for frame in datasets.values():
            common = frame.index if common is None else common.intersection(frame.index)
        assert common is not None
        common = common.sort_values()
        if len(common) < 2:
            raise ValueError("Datasets need at least two shared timestamps")
        aligned = {symbol: frame.loc[common] for symbol, frame in datasets.items()}
        portfolio = Portfolio(
            self.initial_capital, self.commission_rate, allow_short=True
        )
        pending: list[Signal] = []

        for i, timestamp in enumerate(common):
            bars = {
                symbol: frame.loc[timestamp]
                for symbol, frame in aligned.items()
            }
            for signal in pending:
                bar = bars.get(signal.ticker)
                if bar is not None:
                    portfolio.execute_signal(signal, float(bar["open"]))
            pending = []
            marks = {symbol: float(bar["close"]) for symbol, bar in bars.items()}
            value = portfolio.cash + sum(
                position.quantity
                * marks.get(position.ticker, position.avg_cost)
                * position.contract_multiplier
                for position in portfolio.positions.values()
            )
            history = {
                symbol: frame.iloc[: i + 1]
                for symbol, frame in aligned.items()
            }
            pending = self.strategy.on_bars(
                timestamp,
                bars,
                history,
                value,
                dict(portfolio.positions),
            )
            portfolio.mark_to_market(marks, timestamp)

        last_ts = common[-1]
        last_marks = {
            symbol: float(frame.loc[last_ts, "close"])
            for symbol, frame in aligned.items()
        }
        for position in list(portfolio.positions.values()):
            portfolio.execute_signal(
                Signal(
                    last_ts,
                    position.ticker,
                    "SELL" if position.quantity > 0 else "BUY",
                    abs(position.quantity),
                ),
                last_marks[position.ticker],
            )
        portfolio.mark_to_market({}, last_ts)
        metrics = MetricsCalculator.compute(
            portfolio.get_equity_df()["equity"],
            portfolio.trades,
            self.initial_capital,
        )
        return {
            "metrics": metrics.to_dict(),
            "metrics_result": metrics,
            "equity_curve": portfolio.get_equity_df(),
            "trades": portfolio.trades,
        }
