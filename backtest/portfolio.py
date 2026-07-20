from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from backtest.costs import CommissionModel, PercentageCommission
from backtest.strategy import Signal


@dataclass
class Position:
    ticker: str
    quantity: float
    avg_cost: float
    asset_type: str = "STOCK"
    contract_multiplier: float = 1.0
    entry_commission: float = 0.0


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
    contract_multiplier: float = 1.0
    realized_quantity: float = 0.0


class Portfolio:
    def __init__(
        self,
        initial_cash: float,
        commission_rate: float = 0.001,
        allow_short: bool = True,
        commission_model: CommissionModel | None = None,
    ):
        self.initial_cash = initial_cash
        self.cash = initial_cash
        self.commission_rate = commission_rate
        self.commission_model = commission_model or PercentageCommission(
            commission_rate
        )
        self.allow_short = allow_short
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self.equity_curve: list[dict] = []

    # ------------------------------------------------------------------
    # Order execution
    # ------------------------------------------------------------------

    def execute_signal(self, signal: Signal, fill_price: float) -> Trade | None:
        if signal.action == "HOLD" or signal.quantity <= 0:
            return None

        key = signal.ticker
        if signal.action not in {"BUY", "SELL"}:
            return None

        multiplier = float(signal.contract_multiplier or 1.0)
        requested_qty = float(signal.quantity)
        current = self.positions.get(key)
        current_qty = current.quantity if current else 0.0
        direction = 1.0 if signal.action == "BUY" else -1.0

        # A cash account may resize only the portion that increases a long.
        qty = requested_qty
        opening_long_qty = max(0.0, current_qty + direction * qty) - max(
            0.0, current_qty
        )
        if opening_long_qty > 0:
            one_unit_commission = self.commission_model.calculate(
                signal, fill_price, 1, multiplier
            )
            unit_cost = fill_price * multiplier + one_unit_commission
            affordable_open = max(0, int(max(self.cash, 0.0) / unit_cost))
            closing_qty = min(abs(min(current_qty, 0.0)), qty)
            qty = min(qty, closing_qty + affordable_open)
            if qty <= 0:
                return None

        if (
            signal.action == "SELL"
            and current_qty - qty < 0
            and not self.allow_short
        ):
            qty = max(0.0, current_qty)
            if qty <= 0:
                return None

        notional = qty * fill_price * multiplier
        commission = self.commission_model.calculate(
            signal, fill_price, qty, multiplier
        )
        self.cash += direction * -notional - commission

        closing_qty = (
            min(abs(current_qty), qty)
            if current_qty != 0 and current_qty * direction < 0
            else 0.0
        )
        realized_pnl = 0.0
        opening_qty = qty - closing_qty
        new_qty = current_qty + direction * qty

        if current and closing_qty > 0:
            entry_commission_alloc = (
                current.entry_commission * closing_qty / abs(current_qty)
            )
            exit_commission_alloc = commission * closing_qty / qty
            price_pnl = (
                (fill_price - current.avg_cost)
                * closing_qty
                * multiplier
                * (1 if current_qty > 0 else -1)
            )
            realized_pnl = (
                price_pnl - entry_commission_alloc - exit_commission_alloc
            )
            current.entry_commission -= entry_commission_alloc

        if new_qty == 0:
            self.positions.pop(key, None)
        elif current_qty == 0 or current_qty * new_qty < 0:
            self.positions[key] = Position(
                ticker=signal.ticker,
                quantity=new_qty,
                avg_cost=fill_price,
                asset_type=signal.asset_type,
                contract_multiplier=multiplier,
                entry_commission=commission * opening_qty / qty,
            )
        else:
            if current is None:
                current = Position(
                    ticker=signal.ticker,
                    quantity=0.0,
                    avg_cost=fill_price,
                    asset_type=signal.asset_type,
                    contract_multiplier=multiplier,
                )
                self.positions[key] = current
            if opening_qty > 0:
                old_abs = abs(current_qty)
                current.avg_cost = (
                    old_abs * current.avg_cost + opening_qty * fill_price
                ) / (old_abs + opening_qty)
                current.entry_commission += commission * opening_qty / qty
            current.quantity = new_qty

        trade = Trade(
            timestamp=signal.timestamp,
            ticker=key,
            action=signal.action,
            quantity=qty,
            fill_price=fill_price,
            commission=commission,
            pnl=realized_pnl,
            asset_type=signal.asset_type,
            contract_multiplier=multiplier,
            realized_quantity=closing_qty,
        )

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
            pos.quantity
            * prices.get(pos.ticker, pos.avg_cost)
            * pos.contract_multiplier
            for pos in self.positions.values()
        )
        equity = self.cash + position_value + supplemental_equity
        point = {
            "timestamp": timestamp,
            "equity": equity,
            "cash": self.cash,
            "position_value": position_value,
            "supplemental": supplemental_equity,
        }
        if self.equity_curve and self.equity_curve[-1]["timestamp"] == timestamp:
            self.equity_curve[-1] = point
        else:
            self.equity_curve.append(point)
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
