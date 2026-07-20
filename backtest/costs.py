from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from backtest.strategy import Signal


class CommissionModel(ABC):
    @abstractmethod
    def calculate(
        self,
        signal: Signal,
        fill_price: float,
        quantity: float,
        multiplier: float,
    ) -> float:
        """Return the non-negative commission charged for a fill."""


@dataclass(frozen=True)
class PercentageCommission(CommissionModel):
    rate: float = 0.001
    minimum: float = 0.0

    def calculate(
        self,
        signal: Signal,
        fill_price: float,
        quantity: float,
        multiplier: float,
    ) -> float:
        return max(
            self.minimum,
            quantity * fill_price * multiplier * self.rate,
        )


@dataclass(frozen=True)
class PerUnitCommission(CommissionModel):
    per_unit: float
    minimum: float = 0.0
    maximum_pct_notional: float | None = None

    def calculate(
        self,
        signal: Signal,
        fill_price: float,
        quantity: float,
        multiplier: float,
    ) -> float:
        charge = max(self.minimum, quantity * self.per_unit)
        if self.maximum_pct_notional is not None:
            charge = min(
                charge,
                quantity
                * fill_price
                * multiplier
                * self.maximum_pct_notional,
            )
        return charge
