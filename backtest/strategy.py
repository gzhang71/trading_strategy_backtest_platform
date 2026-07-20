from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd


@dataclass
class Signal:
    timestamp: datetime
    ticker: str
    action: str  # 'BUY' | 'SELL' | 'HOLD'
    quantity: float
    asset_type: str = "STOCK"
    order_type: str = "MARKET"  # 'MARKET' | 'LIMIT'
    limit_price: float | None = None
    contract_multiplier: float = 1.0
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class PositionView:
    """Broker-neutral position shape exposed to strategies."""

    ticker: str
    quantity: float
    avg_cost: float = 0.0
    asset_type: str = "STOCK"
    contract_multiplier: float = 1.0


class BaseStrategy(ABC):
    """
    Subclass this and implement on_bar() to define a trading strategy.
    """

    def __init__(self, params: dict = None):
        self.params = params or {}
        self.name = self.__class__.__name__

    def on_start(self, data: pd.DataFrame, portfolio_value: float) -> None:
        """Called once with the full dataset before bar iteration begins."""
        return None

    @abstractmethod
    def on_bar(
        self,
        timestamp: datetime,
        current_bar: pd.Series,
        historical_data: pd.DataFrame,
        portfolio_value: float,
        positions: dict,
    ) -> list[Signal]:
        """
        Called for every bar.  historical_data includes the current bar.
        Return a (possibly empty) list of Signals.
        """

    def on_end(self, portfolio_value: float, positions: dict) -> None:
        """Called once after all bars have been processed."""
        return None

    def reconcile_positions(self, positions: dict) -> None:
        """Restore strategy state from broker positions after a restart."""
        return None

    def get_supplemental_equity(self, bar: pd.Series, timestamp: datetime) -> float:
        """
        Return any equity not tracked by Portfolio (e.g., current options value
        minus premium paid).  Default is 0.
        """
        return 0.0

    def get_asset_prices(
        self, bar: pd.Series, timestamp: datetime
    ) -> dict[str, float]:
        """Return marks for non-primary assets held by the strategy."""
        return {}

    def get_signal_fill_price(
        self,
        signal: Signal,
        timestamp: datetime,
        bar: pd.Series,
        price_field: str,
    ) -> float | None:
        """Optionally provide a timestamp-correct price for a custom asset."""
        return None
