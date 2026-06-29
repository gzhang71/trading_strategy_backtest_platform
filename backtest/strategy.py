from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import pandas as pd


@dataclass
class Signal:
    timestamp: datetime
    ticker: str
    action: str  # 'BUY' | 'SELL' | 'HOLD'
    quantity: float
    asset_type: str = "STOCK"
    order_type: str = "MARKET"  # 'MARKET' | 'LIMIT'
    limit_price: Optional[float] = None
    metadata: dict = field(default_factory=dict)


class BaseStrategy(ABC):
    """
    Subclass this and implement on_bar() to define a trading strategy.
    """

    def __init__(self, params: dict = None):
        self.params = params or {}
        self.name = self.__class__.__name__

    def on_start(self, data: pd.DataFrame, portfolio_value: float) -> None:
        """Called once with the full dataset before bar iteration begins."""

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

    def get_supplemental_equity(self, bar: pd.Series, timestamp: datetime) -> float:
        """
        Return any equity not tracked by Portfolio (e.g., current options value
        minus premium paid).  Default is 0.
        """
        return 0.0
