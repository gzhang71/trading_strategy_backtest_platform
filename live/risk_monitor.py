"""
Daily loss-limit risk monitor.

Tracks portfolio equity from the start of each trading session and raises a
stop signal when either absolute dollar loss or percentage loss exceeds the
configured thresholds.

Usage
-----
    monitor = RiskMonitor(max_loss_dollars=500, max_loss_pct=2.0)
    monitor.initialize(start_equity=100_000)

    # called on each bar or after each fill
    result = monitor.check(current_equity=99_400)
    if result.triggered:
        print(result.reason)
        # → stop the strategy
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class StopResult:
    triggered: bool
    reason: str
    daily_pnl: float          # negative = loss
    daily_pnl_pct: float      # as a percentage of start equity


class RiskMonitor:
    """
    Parameters
    ----------
    max_loss_dollars : float
        Stop the strategy when daily P&L falls below  -max_loss_dollars.
        Set to float('inf') to disable.
    max_loss_pct : float
        Stop the strategy when daily P&L falls below  -max_loss_pct % of
        start-of-day equity.  Set to float('inf') to disable.
    """

    def __init__(self, max_loss_dollars: float, max_loss_pct: float):
        if max_loss_dollars <= 0 or max_loss_pct <= 0:
            raise ValueError("Loss limits must be positive numbers.")
        self.max_loss_dollars = max_loss_dollars
        self.max_loss_pct = max_loss_pct

        self._start_equity: Optional[float] = None
        self._start_time: Optional[datetime] = None
        self._stop_result: Optional[StopResult] = None

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def initialize(self, start_equity: float) -> None:
        """Call once at the start of each trading session."""
        if start_equity <= 0:
            raise ValueError(f"start_equity must be positive, got {start_equity}")
        self._start_equity = start_equity
        self._start_time = datetime.now()
        self._stop_result = None

    # ------------------------------------------------------------------
    # Core check — call on every bar and after every fill
    # ------------------------------------------------------------------

    def check(self, current_equity: float) -> StopResult:
        """
        Return a StopResult.  If already stopped, returns the original result
        so the caller does not need to track state separately.
        """
        if self._stop_result is not None and self._stop_result.triggered:
            return self._stop_result

        if self._start_equity is None:
            return StopResult(False, "Monitor not initialised", 0.0, 0.0)

        daily_pnl = current_equity - self._start_equity
        daily_pnl_pct = daily_pnl / self._start_equity * 100

        result = self._evaluate(daily_pnl, daily_pnl_pct)
        if result.triggered:
            self._stop_result = result
        return result

    # ------------------------------------------------------------------
    # Read-only helpers
    # ------------------------------------------------------------------

    @property
    def is_stopped(self) -> bool:
        return self._stop_result is not None and self._stop_result.triggered

    @property
    def start_equity(self) -> Optional[float]:
        return self._start_equity

    def status_line(self, current_equity: float) -> str:
        """Human-readable one-liner for logging."""
        if self._start_equity is None:
            return "RiskMonitor: not initialised"
        pnl = current_equity - self._start_equity
        pct = pnl / self._start_equity * 100
        limit_d = self.max_loss_dollars
        limit_p = self.max_loss_pct
        return (
            f"Daily P&L: ${pnl:+,.2f} ({pct:+.2f}%)  "
            f"| Limits: -${limit_d:,.0f} / -{limit_p:.1f}%"
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _evaluate(self, daily_pnl: float, daily_pnl_pct: float) -> StopResult:
        if daily_pnl < -self.max_loss_dollars:
            return StopResult(
                triggered=True,
                reason=(
                    f"Daily loss ${-daily_pnl:,.2f} exceeded "
                    f"dollar limit ${self.max_loss_dollars:,.2f}"
                ),
                daily_pnl=daily_pnl,
                daily_pnl_pct=daily_pnl_pct,
            )

        if daily_pnl_pct < -self.max_loss_pct:
            return StopResult(
                triggered=True,
                reason=(
                    f"Daily loss {-daily_pnl_pct:.2f}% exceeded "
                    f"percentage limit {self.max_loss_pct:.2f}%"
                ),
                daily_pnl=daily_pnl,
                daily_pnl_pct=daily_pnl_pct,
            )

        return StopResult(
            triggered=False,
            reason="",
            daily_pnl=daily_pnl,
            daily_pnl_pct=daily_pnl_pct,
        )
