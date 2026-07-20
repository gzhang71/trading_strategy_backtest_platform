from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from backtest.costs import CommissionModel
from backtest.portfolio import Portfolio
from backtest.strategy import BaseStrategy, Signal
from config.settings import COMMISSION_RATE, INITIAL_CAPITAL


@dataclass(frozen=True)
class RejectedOrder:
    signal: Signal
    timestamp: datetime
    reason: str


class BacktestEngine:
    """Event-driven bar simulator with configurable, bias-aware fills."""

    def __init__(
        self,
        strategy: BaseStrategy,
        initial_capital: float = INITIAL_CAPITAL,
        commission_rate: float = COMMISSION_RATE,
        execution_timing: str = "next_open",
        slippage_bps: float = 0.0,
        bid_ask_spread_bps: float = 0.0,
        allow_short: bool = True,
        liquidate_at_end: bool = True,
        bars_per_year: float | None = None,
        commission_model: CommissionModel | None = None,
    ):
        if execution_timing not in {"next_open", "same_close"}:
            raise ValueError("execution_timing must be 'next_open' or 'same_close'")
        if slippage_bps < 0 or bid_ask_spread_bps < 0:
            raise ValueError("Execution costs cannot be negative")
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.commission_rate = commission_rate
        self.execution_timing = execution_timing
        self.slippage_bps = slippage_bps
        self.bid_ask_spread_bps = bid_ask_spread_bps
        self.allow_short = allow_short
        self.liquidate_at_end = liquidate_at_end
        self.bars_per_year = bars_per_year
        self.commission_model = commission_model
        self.portfolio = self._new_portfolio()
        self.signals_log: list[dict] = []
        self.rejected_orders: list[RejectedOrder] = []

    def _new_portfolio(self) -> Portfolio:
        return Portfolio(
            self.initial_capital,
            self.commission_rate,
            allow_short=self.allow_short,
            commission_model=self.commission_model,
        )

    def run(self, data: pd.DataFrame) -> dict:
        self._validate_data(data)
        data = data.copy().sort_index()
        self.portfolio = self._new_portfolio()
        self.signals_log = []
        self.rejected_orders = []
        pending: list[Signal] = []
        self.strategy.on_start(data, self.portfolio.cash)

        for i, (timestamp, current_bar) in enumerate(data.iterrows()):
            timestamp = pd.Timestamp(timestamp)

            if pending:
                for signal in pending:
                    self._execute(signal, timestamp, current_bar, "open")
                pending = []

            marks = self._marks(current_bar, timestamp)
            portfolio_value = self._estimate_portfolio_value(marks)
            historical = data.iloc[: i + 1]
            signals = self.strategy.on_bar(
                timestamp=timestamp,
                current_bar=current_bar,
                historical_data=historical,
                portfolio_value=portfolio_value,
                positions=dict(self.portfolio.positions),
            )
            if signals is None:
                signals = []

            for signal in signals:
                if "adjust_cash" in signal.metadata:
                    self.portfolio.adjust_cash(float(signal.metadata["adjust_cash"]))
                if signal.action == "HOLD":
                    continue
                if self.execution_timing == "same_close":
                    self._execute(signal, timestamp, current_bar, "close")
                else:
                    pending.append(signal)

            marks = self._marks(current_bar, timestamp)
            self.portfolio.mark_to_market(
                marks,
                timestamp,
                self.strategy.get_supplemental_equity(current_bar, timestamp),
            )

        last_ts = pd.Timestamp(data.index[-1])
        last_bar = data.iloc[-1]
        for signal in pending:
            self.rejected_orders.append(
                RejectedOrder(signal, last_ts, "end_of_data_before_next_bar")
            )

        if self.liquidate_at_end:
            marks = self._marks(last_bar, last_ts)
            for position in list(self.portfolio.positions.values()):
                action = "SELL" if position.quantity > 0 else "BUY"
                signal = Signal(
                    timestamp=last_ts,
                    ticker=position.ticker,
                    action=action,
                    quantity=abs(position.quantity),
                    asset_type=position.asset_type,
                    contract_multiplier=position.contract_multiplier,
                    metadata={"forced_liquidation": True},
                )
                raw_price = marks.get(position.ticker)
                if raw_price is None:
                    self.rejected_orders.append(
                        RejectedOrder(signal, last_ts, "missing_liquidation_price")
                    )
                    continue
                self._execute_at_price(signal, last_ts, float(raw_price))

            self.portfolio.mark_to_market(
                {},
                last_ts,
                0.0 if not self.portfolio.positions else
                self.strategy.get_supplemental_equity(last_bar, last_ts),
            )

        self.strategy.on_end(
            self.portfolio.cash, dict(self.portfolio.positions)
        )
        bars_per_year = self.bars_per_year or self._infer_bars_per_year(data.index)
        metrics_result = self.portfolio.get_metrics_result(bars_per_year)
        return {
            "metrics": metrics_result.to_dict(),
            "metrics_result": metrics_result,
            "equity_curve": self.portfolio.get_equity_df(),
            "trades": self.portfolio.trades,
            "signals": self.signals_log,
            "rejected_orders": self.rejected_orders,
            "price_data": data,
            "config": {
                "execution_timing": self.execution_timing,
                "slippage_bps": self.slippage_bps,
                "bid_ask_spread_bps": self.bid_ask_spread_bps,
                "bars_per_year": bars_per_year,
            },
        }

    def _execute(
        self,
        signal: Signal,
        timestamp: datetime,
        bar: pd.Series,
        price_field: str,
    ) -> None:
        custom = self.strategy.get_signal_fill_price(
            signal, timestamp, bar, price_field
        )
        raw_price = (
            custom
            if custom is not None
            else self._resolve_fill_price(signal, bar, price_field)
        )
        if raw_price is None:
            self.rejected_orders.append(
                RejectedOrder(signal, timestamp, "price_not_reached_or_missing")
            )
            return
        self._execute_at_price(signal, timestamp, float(raw_price))

    def _execute_at_price(
        self, signal: Signal, timestamp: datetime, raw_price: float
    ) -> None:
        fill_price = self._apply_execution_cost(signal.action, raw_price)
        actual = Signal(
            timestamp=timestamp,
            ticker=signal.ticker,
            action=signal.action,
            quantity=signal.quantity,
            asset_type=signal.asset_type,
            order_type=signal.order_type,
            limit_price=signal.limit_price,
            contract_multiplier=signal.contract_multiplier,
            metadata=signal.metadata,
        )
        trade = self.portfolio.execute_signal(actual, fill_price)
        if trade is None:
            self.rejected_orders.append(
                RejectedOrder(signal, timestamp, "portfolio_rejected")
            )
            return
        self.signals_log.append(
            {
                "timestamp": timestamp,
                "ticker": trade.ticker,
                "action": trade.action,
                "quantity": trade.quantity,
                "fill_price": trade.fill_price,
                "asset_type": trade.asset_type,
                "metadata": signal.metadata,
            }
        )

    def _marks(
        self, bar: pd.Series, timestamp: datetime
    ) -> dict[str, float]:
        marks = {
            position.ticker: float(bar["close"])
            for position in self.portfolio.positions.values()
            if position.asset_type == "STOCK"
        }
        marks.update(self.strategy.get_asset_prices(bar, timestamp))
        return marks

    def _estimate_portfolio_value(self, marks: dict[str, float]) -> float:
        return self.portfolio.cash + sum(
            p.quantity * marks.get(p.ticker, p.avg_cost) * p.contract_multiplier
            for p in self.portfolio.positions.values()
        )

    def _apply_execution_cost(self, action: str, price: float) -> float:
        half_spread = self.bid_ask_spread_bps / 2
        bps = self.slippage_bps + half_spread
        direction = 1 if action == "BUY" else -1
        return price * (1 + direction * bps / 10_000)

    @staticmethod
    def _resolve_fill_price(
        signal: Signal, bar: pd.Series, price_field: str
    ) -> float | None:
        if signal.order_type == "MARKET":
            return float(bar[price_field])
        if signal.order_type != "LIMIT" or signal.limit_price is None:
            return None
        limit = float(signal.limit_price)
        opening = float(bar["open"])
        if signal.action == "BUY" and float(bar["low"]) <= limit:
            return min(opening, limit)
        if signal.action == "SELL" and float(bar["high"]) >= limit:
            return max(opening, limit)
        return None

    @staticmethod
    def _validate_data(data: pd.DataFrame) -> None:
        if data.empty:
            raise ValueError("Price data is empty — nothing to backtest.")
        required = {"open", "high", "low", "close", "volume"}
        missing = required - set(data.columns)
        if missing:
            raise ValueError(f"Price data is missing columns: {sorted(missing)}")
        if not isinstance(data.index, pd.DatetimeIndex):
            raise TypeError("Price data must use a DatetimeIndex")
        if data.index.has_duplicates:
            raise ValueError("Price data contains duplicate timestamps")
        if data[list(required)].isna().any().any():
            raise ValueError("Price data contains missing OHLCV values")
        invalid = (data["low"] > data[["open", "close", "high"]].min(axis=1)) | (
            data["high"] < data[["open", "close", "low"]].max(axis=1)
        )
        if invalid.any():
            raise ValueError("Price data contains invalid OHLC ranges")

    @staticmethod
    def _infer_bars_per_year(index: pd.DatetimeIndex) -> float:
        if len(index) < 2:
            return 252.0
        median = pd.Series(index).sort_values().diff().dropna().median()
        seconds = median.total_seconds()
        if seconds <= 90:
            return 252 * 390
        if seconds <= 3700:
            return 252 * 6.5
        if seconds <= 4 * 3700:
            return 252 * 2
        return 252.0
