from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import pandas as pd

from backtest.strategy import Signal


@dataclass
class Position:
    ticker: str
    quantity: float
    avg_cost: float
    asset_type: str = "STOCK"


@dataclass
class Trade:
    timestamp: datetime
    ticker: str
    action: str
    quantity: float
    fill_price: float
    commission: float
    pnl: float = 0.0
    asset_type: str = "STOCK"


class Portfolio:
    def __init__(self, initial_cash: float, commission_rate: float = 0.001):
        self.initial_cash = initial_cash
        self.cash = initial_cash
        self.commission_rate = commission_rate
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self.equity_curve: list[dict] = []

    # ------------------------------------------------------------------
    # Order execution
    # ------------------------------------------------------------------

    def execute_signal(self, signal: Signal, fill_price: float) -> Optional[Trade]:
        if signal.action == "HOLD" or signal.quantity <= 0:
            return None

        key = signal.ticker
        commission = signal.quantity * fill_price * self.commission_rate

        if signal.action == "BUY":
            cost = signal.quantity * fill_price + commission
            if cost > self.cash:
                affordable_qty = int(
                    self.cash / (fill_price * (1 + self.commission_rate))
                )
                if affordable_qty <= 0:
                    return None
                signal = Signal(
                    timestamp=signal.timestamp,
                    ticker=signal.ticker,
                    action="BUY",
                    quantity=affordable_qty,
                    asset_type=signal.asset_type,
                    order_type=signal.order_type,
                )
                commission = signal.quantity * fill_price * self.commission_rate
                cost = signal.quantity * fill_price + commission

            self.cash -= cost

            if key in self.positions:
                pos = self.positions[key]
                new_qty = pos.quantity + signal.quantity
                pos.avg_cost = (
                    pos.quantity * pos.avg_cost + signal.quantity * fill_price
                ) / new_qty
                pos.quantity = new_qty
            else:
                self.positions[key] = Position(
                    ticker=signal.ticker,
                    quantity=signal.quantity,
                    avg_cost=fill_price,
                    asset_type=signal.asset_type,
                )

            trade = Trade(
                timestamp=signal.timestamp,
                ticker=key,
                action="BUY",
                quantity=signal.quantity,
                fill_price=fill_price,
                commission=commission,
                asset_type=signal.asset_type,
            )

        elif signal.action == "SELL":
            if key not in self.positions or self.positions[key].quantity <= 0:
                return None

            qty = min(signal.quantity, self.positions[key].quantity)
            avg_cost = self.positions[key].avg_cost
            commission = qty * fill_price * self.commission_rate
            proceeds = qty * fill_price - commission
            pnl = (fill_price - avg_cost) * qty - commission

            self.cash += proceeds
            self.positions[key].quantity -= qty
            if self.positions[key].quantity <= 0:
                del self.positions[key]

            trade = Trade(
                timestamp=signal.timestamp,
                ticker=key,
                action="SELL",
                quantity=qty,
                fill_price=fill_price,
                commission=commission,
                pnl=pnl,
                asset_type=signal.asset_type,
            )
        else:
            return None

        self.trades.append(trade)
        return trade

    def adjust_cash(self, amount: float) -> None:
        """Directly adjust cash (e.g., to deduct option premium paid externally)."""
        self.cash += amount

    # ------------------------------------------------------------------
    # Valuation
    # ------------------------------------------------------------------

    def mark_to_market(
        self,
        prices: dict[str, float],
        timestamp: datetime,
        supplemental_equity: float = 0.0,
    ) -> float:
        position_value = sum(
            pos.quantity * prices.get(pos.ticker, pos.avg_cost)
            for pos in self.positions.values()
        )
        equity = self.cash + position_value + supplemental_equity
        self.equity_curve.append(
            {
                "timestamp": timestamp,
                "equity": equity,
                "cash": self.cash,
                "position_value": position_value,
                "supplemental": supplemental_equity,
            }
        )
        return equity

    def get_equity_df(self) -> pd.DataFrame:
        return pd.DataFrame(self.equity_curve).set_index("timestamp")

    # ------------------------------------------------------------------
    # Performance metrics
    # ------------------------------------------------------------------

    def get_metrics_result(self, bars_per_year: float = 252 * 6.5):
        """Return a full MetricsResult object (rich, typed)."""
        from metrics.calculator import MetricsCalculator
        if len(self.equity_curve) < 2:
            from metrics.calculator import MetricsCalculator
            return MetricsCalculator._empty(self.initial_cash)
        eq = self.get_equity_df()["equity"]
        return MetricsCalculator.compute(eq, self.trades, self.initial_cash, bars_per_year)

    def get_metrics(self, bars_per_year: float = 252 * 6.5) -> dict:
        """Return flat metrics dict (backward-compatible with previous format)."""
        return self.get_metrics_result(bars_per_year).to_dict()
