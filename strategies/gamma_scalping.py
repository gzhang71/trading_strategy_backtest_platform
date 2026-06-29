"""
Gamma Scalping strategy — long ATM straddle + continuous delta hedging.

How it works
------------
1. At the start, we buy one ATM straddle (call + put with the same strike
   and expiry nearest to `target_dte` days out).  The premium is deducted
   from portfolio cash via Portfolio.adjust_cash().

2. On every bar we:
   a. Look up the current call + put closing prices (and greeks) from the
      pre-fetched options DataFrames.
   b. Compute the net portfolio delta:
          net_delta = call_delta + put_delta
                    + stock_hedge_shares / (contracts * 100)
   c. If |net_delta| > hedge_threshold, trade the underlying stock to bring
      delta back to zero.
   d. If the current contract is within 3 days of expiry, roll to the next
      available contract.

3. get_supplemental_equity() returns the live mark-to-market P&L of the
   option position so the engine can add it to the equity curve.

Black-Scholes fallback
----------------------
When real greeks are absent from the stored option prices, the strategy
falls back to B-S formulas using the stored implied_volatility.
"""
from __future__ import annotations

import math
from datetime import datetime, date, timedelta
from typing import Optional

import numpy as np
import pandas as pd
from scipy.stats import norm

from backtest.strategy import BaseStrategy, Signal
from data.data_manager import DataManager


# ---------------------------------------------------------------------------
# Black-Scholes helpers
# ---------------------------------------------------------------------------

def _bs_price(S: float, K: float, T: float, r: float, sigma: float, opt: str) -> float:
    if T <= 0 or sigma <= 0:
        intrinsic = max(S - K, 0) if opt == "call" else max(K - S, 0)
        return intrinsic
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if opt == "call":
        return S * norm.cdf(d1) - K * math.exp(-r * T) * norm.cdf(d2)
    return K * math.exp(-r * T) * norm.cdf(-d2) - S * norm.cdf(-d1)


def _bs_greeks(S: float, K: float, T: float, r: float, sigma: float, opt: str) -> dict:
    if T <= 0 or sigma <= 0:
        return {"delta": (1.0 if opt == "call" else -1.0) if S > K else 0.0,
                "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    gamma = norm.pdf(d1) / (S * sigma * math.sqrt(T))
    theta_day = (
        -(S * norm.pdf(d1) * sigma) / (2 * math.sqrt(T))
        - r * K * math.exp(-r * T) * (norm.cdf(d2) if opt == "call" else norm.cdf(-d2))
    ) / 365
    vega = S * norm.pdf(d1) * math.sqrt(T) / 100
    if opt == "call":
        delta = norm.cdf(d1)
    else:
        delta = norm.cdf(d1) - 1
    return {"delta": delta, "gamma": gamma, "theta": theta_day, "vega": vega}


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

class GammaScalpingStrategy(BaseStrategy):
    """
    Parameters
    ----------
    ticker          : underlying symbol (e.g. 'SPY')
    target_dte      : target days-to-expiry for the straddle (default 30)
    hedge_threshold : rehedge when |net_delta| exceeds this fraction of 1 contract's
                      notional delta (default 0.05 = 5 deltas per 100-share contract)
    contracts       : number of straddle contracts (default 1)
    risk_free_rate  : annualised risk-free rate used in B-S fallback (default 0.05)
    default_iv      : assumed IV when neither DB nor B-S IV is available (default 0.20)
    call_df         : pre-loaded call price DataFrame (index=timestamp)
    put_df          : pre-loaded put price DataFrame (index=timestamp)
    """

    def __init__(self, params: dict = None):
        super().__init__(params)
        self.ticker: str = self.params.get("ticker", "SPY")
        self.target_dte: int = self.params.get("target_dte", 30)
        self.hedge_threshold: float = self.params.get("hedge_threshold", 0.05)
        self.contracts: int = self.params.get("contracts", 1)
        self.risk_free_rate: float = self.params.get("risk_free_rate", 0.05)
        self.default_iv: float = self.params.get("default_iv", 0.20)

        # Pre-loaded option price DataFrames (set by the demo script)
        self._call_df: pd.DataFrame = self.params.get("call_df", pd.DataFrame())
        self._put_df: pd.DataFrame = self.params.get("put_df", pd.DataFrame())

        # Internal state
        self._call_strike: float = 0.0
        self._put_strike: float = 0.0
        self._call_expiry: Optional[date] = None
        self._put_expiry: Optional[date] = None
        self._initial_premium: float = 0.0
        self._current_option_value: float = 0.0
        self._stock_hedge_shares: int = 0  # net shares held for hedging
        self._portfolio_ref: Optional[object] = None  # set by engine if needed

        # For reporting
        self.delta_history: list[dict] = []
        self.option_pnl_history: list[dict] = []

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self, data: pd.DataFrame, portfolio_value: float) -> None:
        if self._call_df.empty or self._put_df.empty:
            raise RuntimeError(
                "GammaScalpingStrategy requires call_df and put_df in params. "
                "Run fetch_and_store_option_prices() first and pass the result "
                "DataFrames via params['call_df'] and params['put_df']."
            )

        # Derive strike / expiry from the DataFrames
        self._call_strike = float(self._call_df["strike"].iloc[0])
        self._put_strike = float(self._put_df["strike"].iloc[0])
        self._call_expiry = self._call_df["expiration"].iloc[0]
        self._put_expiry = self._put_df["expiration"].iloc[0]

        # Record initial cost (first available close price)
        first_call = self._first_valid_close(self._call_df)
        first_put = self._first_valid_close(self._put_df)
        self._initial_premium = (first_call + first_put) * self.contracts * 100
        self._current_option_value = self._initial_premium

        print(
            f"[GammaScalping] Straddle opened: "
            f"Call K={self._call_strike} exp={self._call_expiry}, "
            f"Put K={self._put_strike} exp={self._put_expiry}, "
            f"Premium paid=${self._initial_premium:,.2f}"
        )

    def on_bar(
        self,
        timestamp: datetime,
        current_bar: pd.Series,
        historical_data: pd.DataFrame,
        portfolio_value: float,
        positions: dict,
    ) -> list[Signal]:
        S = current_bar["close"]
        signals: list[Signal] = []

        # Deduct option premium from cash on the very first bar
        if len(historical_data) == 1 and self._initial_premium > 0:
            # We signal this via metadata; the engine calls portfolio.adjust_cash
            signals.append(
                Signal(
                    timestamp=timestamp,
                    ticker=self.ticker,
                    action="HOLD",
                    quantity=0,
                    metadata={"adjust_cash": -self._initial_premium},
                )
            )

        # Retrieve option greeks for this bar
        call_price, call_delta, call_gamma = self._option_row(
            self._call_df, timestamp, S, self._call_strike, self._call_expiry, "call"
        )
        put_price, put_delta, put_gamma = self._option_row(
            self._put_df, timestamp, S, self._put_strike, self._put_expiry, "put"
        )

        self._current_option_value = (call_price + put_price) * self.contracts * 100

        # Net portfolio delta (normalised to fraction of one full lot)
        option_delta = (call_delta + put_delta) * self.contracts
        hedge_delta = self._stock_hedge_shares / 100  # +1 per 100 shares long
        net_delta = option_delta + hedge_delta

        self.delta_history.append(
            {
                "timestamp": timestamp,
                "net_delta": net_delta,
                "option_delta": option_delta,
                "hedge_shares": self._stock_hedge_shares,
            }
        )
        self.option_pnl_history.append(
            {
                "timestamp": timestamp,
                "option_value": self._current_option_value,
                "option_pnl": self._current_option_value - self._initial_premium,
            }
        )

        # Delta hedge: trade underlying to drive net_delta toward 0
        if abs(net_delta) > self.hedge_threshold:
            # shares to trade: net_delta * 100 per contract (negative = buy)
            shares_to_trade = -int(round(net_delta * 100))
            if shares_to_trade > 0:
                signals.append(
                    Signal(
                        timestamp=timestamp,
                        ticker=self.ticker,
                        action="BUY",
                        quantity=shares_to_trade,
                        metadata={"reason": "delta_hedge", "net_delta_before": net_delta},
                    )
                )
                self._stock_hedge_shares += shares_to_trade
            elif shares_to_trade < 0:
                qty = abs(shares_to_trade)
                signals.append(
                    Signal(
                        timestamp=timestamp,
                        ticker=self.ticker,
                        action="SELL",
                        quantity=qty,
                        metadata={"reason": "delta_hedge", "net_delta_before": net_delta},
                    )
                )
                self._stock_hedge_shares -= qty

        return signals

    def on_end(self, portfolio_value: float, positions: dict) -> None:
        print(
            f"[GammaScalping] Final option value: ${self._current_option_value:,.2f}  "
            f"Option P&L: ${self._current_option_value - self._initial_premium:,.2f}"
        )

    def get_supplemental_equity(self, bar: pd.Series, timestamp: datetime) -> float:
        return self._current_option_value - self._initial_premium

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _first_valid_close(self, df: pd.DataFrame) -> float:
        col = df["close"].dropna()
        return float(col.iloc[0]) if not col.empty else 0.0

    def _option_row(
        self,
        df: pd.DataFrame,
        timestamp: datetime,
        S: float,
        K: float,
        expiry: date,
        opt_type: str,
    ) -> tuple[float, float, float]:
        """Return (price, delta, gamma) for the given timestamp, with B-S fallback."""
        price = delta = gamma = None

        if not df.empty:
            # Forward-fill: use latest available row up to timestamp
            avail = df[df.index <= timestamp]
            if not avail.empty:
                row = avail.iloc[-1]
                price = row.get("close") if pd.notna(row.get("close")) else None
                delta = row.get("delta") if pd.notna(row.get("delta")) else None
                gamma = row.get("gamma") if pd.notna(row.get("gamma")) else None
                iv = row.get("iv") if pd.notna(row.get("iv")) else self.default_iv
            else:
                iv = self.default_iv
        else:
            iv = self.default_iv

        # B-S fallback for missing values
        T = max((expiry - timestamp.date()).days, 0) / 365.0
        if price is None:
            price = _bs_price(S, K, T, self.risk_free_rate, iv, opt_type)
        if delta is None or gamma is None:
            greeks = _bs_greeks(S, K, T, self.risk_free_rate, iv, opt_type)
            delta = greeks["delta"] if delta is None else delta
            gamma = greeks["gamma"] if gamma is None else gamma

        return float(price), float(delta), float(gamma)

    def get_delta_df(self) -> pd.DataFrame:
        if not self.delta_history:
            return pd.DataFrame()
        return pd.DataFrame(self.delta_history).set_index("timestamp")

    def get_option_pnl_df(self) -> pd.DataFrame:
        if not self.option_pnl_history:
            return pd.DataFrame()
        return pd.DataFrame(self.option_pnl_history).set_index("timestamp")
