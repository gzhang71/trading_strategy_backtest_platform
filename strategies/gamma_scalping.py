"""Long-straddle gamma scalping with first-class option accounting."""
from __future__ import annotations

import math
from datetime import date, datetime

import pandas as pd
from scipy.stats import norm

from backtest.strategy import BaseStrategy, Signal


def _bs_price(
    S: float, K: float, T: float, r: float, sigma: float, opt: str
) -> float:
    if T <= 0 or sigma <= 0:
        return max(S - K, 0) if opt == "call" else max(K - S, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (
        sigma * math.sqrt(T)
    )
    d2 = d1 - sigma * math.sqrt(T)
    if opt == "call":
        return S * norm.cdf(d1) - K * math.exp(-r * T) * norm.cdf(d2)
    return K * math.exp(-r * T) * norm.cdf(-d2) - S * norm.cdf(-d1)


def _bs_greeks(
    S: float, K: float, T: float, r: float, sigma: float, opt: str
) -> dict:
    if T <= 0 or sigma <= 0:
        if opt == "call":
            delta = 1.0 if S > K else 0.0
        else:
            delta = -1.0 if S < K else 0.0
        return {"delta": delta, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (
        sigma * math.sqrt(T)
    )
    d2 = d1 - sigma * math.sqrt(T)
    gamma = norm.pdf(d1) / (S * sigma * math.sqrt(T))
    theta_day = (
        -(S * norm.pdf(d1) * sigma) / (2 * math.sqrt(T))
        - r
        * K
        * math.exp(-r * T)
        * (norm.cdf(d2) if opt == "call" else norm.cdf(-d2))
    ) / 365
    vega = S * norm.pdf(d1) * math.sqrt(T) / 100
    delta = norm.cdf(d1) if opt == "call" else norm.cdf(d1) - 1
    return {"delta": delta, "gamma": gamma, "theta": theta_day, "vega": vega}


class GammaScalpingStrategy(BaseStrategy):
    """Buy paired ATM options, delta hedge, and roll before expiry."""

    def __init__(self, params: dict = None):
        super().__init__(params)
        self.ticker = self.params.get("ticker", "SPY")
        self.target_dte = int(self.params.get("target_dte", 30))
        self.roll_dte = int(self.params.get("roll_dte", 3))
        self.hedge_threshold = float(
            self.params.get("hedge_threshold", 0.05)
        )
        self.contracts = int(self.params.get("contracts", 1))
        self.risk_free_rate = float(
            self.params.get("risk_free_rate", 0.05)
        )
        self.default_iv = float(self.params.get("default_iv", 0.20))
        self._pairs = self._normalise_pairs()
        self._pair_index = 0
        self._entry_queued = False
        self._completed = False
        self._option_frames: dict[str, pd.DataFrame] = {}
        self._initial_option_cost = 0.0
        self._current_option_value = 0.0
        self._end_timestamp: pd.Timestamp | None = None
        self.delta_history: list[dict] = []
        self.option_pnl_history: list[dict] = []
        self._index_frames()

    def _normalise_pairs(self) -> list[tuple[pd.DataFrame, pd.DataFrame]]:
        supplied = self.params.get("option_pairs")
        if supplied:
            return list(supplied)
        call_df = self.params.get("call_df", pd.DataFrame())
        put_df = self.params.get("put_df", pd.DataFrame())
        if not call_df.empty and not put_df.empty:
            return [(call_df, put_df)]
        return []

    def _index_frames(self) -> None:
        self._option_frames = {}
        for call_df, put_df in self._pairs:
            for frame in (call_df, put_df):
                if not frame.empty:
                    self._option_frames[str(frame["option_ticker"].iloc[0])] = frame

    def on_start(self, data: pd.DataFrame, portfolio_value: float) -> None:
        if not self._pairs:
            self._pairs = [self._build_synthetic_pair(data)]
            self._index_frames()
        self._validate_pairs()
        self._pair_index = 0
        self._entry_queued = False
        self._completed = False
        self._initial_option_cost = 0.0
        self._current_option_value = 0.0
        self._end_timestamp = pd.Timestamp(data.index[-1])
        self.delta_history = []
        self.option_pnl_history = []

    def on_bar(
        self,
        timestamp: datetime,
        current_bar: pd.Series,
        historical_data: pd.DataFrame,
        portfolio_value: float,
        positions: dict,
    ) -> list[Signal]:
        if self._completed:
            return []
        timestamp = pd.Timestamp(timestamp)
        spot = float(current_bar["close"])
        signals: list[Signal] = []
        call_df, put_df = self._pairs[self._pair_index]
        call_ticker = str(call_df["option_ticker"].iloc[0])
        put_ticker = str(put_df["option_ticker"].iloc[0])

        call_qty = self._position_qty(positions, call_ticker)
        put_qty = self._position_qty(positions, put_ticker)
        if not self._entry_queued and call_qty == 0 and put_qty == 0:
            signals.extend(self._open_pair(timestamp, call_ticker, put_ticker))
            self._entry_queued = True
            call_price = self._option_row(call_df, timestamp, spot, "call")[0]
            put_price = self._option_row(put_df, timestamp, spot, "put")[0]
            self._initial_option_cost += (
                call_price + put_price
            ) * self.contracts * 100
            return signals

        # Wait for the engine/broker to confirm the queued entry through positions.
        if call_qty <= 0 or put_qty <= 0:
            return signals

        expiry = self._expiry(call_df)
        dte = (expiry - timestamp.date()).days
        if dte <= self.roll_dte:
            signals.extend(
                self._close_pair(
                    timestamp, call_ticker, call_qty, put_ticker, put_qty
                )
            )
            if self._pair_index + 1 < len(self._pairs):
                self._pair_index += 1
                next_call, next_put = self._pairs[self._pair_index]
                next_call_ticker = str(next_call["option_ticker"].iloc[0])
                next_put_ticker = str(next_put["option_ticker"].iloc[0])
                signals.extend(
                    self._open_pair(
                        timestamp, next_call_ticker, next_put_ticker
                    )
                )
                cp = self._option_row(next_call, timestamp, spot, "call")[0]
                pp = self._option_row(next_put, timestamp, spot, "put")[0]
                self._initial_option_cost += (cp + pp) * self.contracts * 100
            else:
                self._completed = True
            return signals

        call_price, call_delta, call_gamma = self._option_row(
            call_df, timestamp, spot, "call"
        )
        put_price, put_delta, put_gamma = self._option_row(
            put_df, timestamp, spot, "put"
        )
        self._current_option_value = (
            call_price * call_qty + put_price * put_qty
        ) * 100

        stock_shares = self._position_qty(positions, self.ticker)
        option_delta_shares = (
            call_delta * call_qty + put_delta * put_qty
        ) * 100
        net_delta_shares = option_delta_shares + stock_shares
        threshold_shares = self.hedge_threshold * 100 * max(
            call_qty, put_qty, 1
        )

        self.delta_history.append(
            {
                "timestamp": timestamp,
                "net_delta": net_delta_shares / 100,
                "option_delta": option_delta_shares / 100,
                "hedge_shares": stock_shares,
                "gamma": (call_gamma * call_qty + put_gamma * put_qty) * 100,
            }
        )
        self.option_pnl_history.append(
            {
                "timestamp": timestamp,
                "option_value": self._current_option_value,
                "option_pnl": self._current_option_value
                - self._initial_option_cost,
            }
        )

        if timestamp == self._end_timestamp:
            return signals

        if abs(net_delta_shares) > threshold_shares:
            shares = -int(round(net_delta_shares))
            if shares:
                signals.append(
                    Signal(
                        timestamp=timestamp,
                        ticker=self.ticker,
                        action="BUY" if shares > 0 else "SELL",
                        quantity=abs(shares),
                        metadata={
                            "reason": "delta_hedge",
                            "net_delta_before": net_delta_shares / 100,
                        },
                    )
                )
        return signals

    def _open_pair(
        self, timestamp: datetime, call_ticker: str, put_ticker: str
    ) -> list[Signal]:
        return [
            Signal(
                timestamp,
                call_ticker,
                "BUY",
                self.contracts,
                asset_type="OPTION",
                contract_multiplier=100,
                metadata={"option_ticker": call_ticker, "reason": "open_straddle"},
            ),
            Signal(
                timestamp,
                put_ticker,
                "BUY",
                self.contracts,
                asset_type="OPTION",
                contract_multiplier=100,
                metadata={"option_ticker": put_ticker, "reason": "open_straddle"},
            ),
        ]

    @staticmethod
    def _close_pair(
        timestamp: datetime,
        call_ticker: str,
        call_qty: float,
        put_ticker: str,
        put_qty: float,
    ) -> list[Signal]:
        return [
            Signal(
                timestamp,
                call_ticker,
                "SELL",
                call_qty,
                asset_type="OPTION",
                contract_multiplier=100,
                metadata={"option_ticker": call_ticker, "reason": "roll_or_expiry"},
            ),
            Signal(
                timestamp,
                put_ticker,
                "SELL",
                put_qty,
                asset_type="OPTION",
                contract_multiplier=100,
                metadata={"option_ticker": put_ticker, "reason": "roll_or_expiry"},
            ),
        ]

    def get_asset_prices(
        self, bar: pd.Series, timestamp: datetime
    ) -> dict[str, float]:
        spot = float(bar["close"])
        marks = {}
        for ticker, frame in self._option_frames.items():
            opt_type = str(frame["option_type"].iloc[0]).lower()
            marks[ticker] = self._option_row(
                frame, pd.Timestamp(timestamp), spot, opt_type
            )[0]
        return marks

    def get_signal_fill_price(
        self,
        signal: Signal,
        timestamp: datetime,
        bar: pd.Series,
        price_field: str,
    ) -> float | None:
        frame = self._option_frames.get(signal.ticker)
        if frame is None:
            return None
        opt_type = str(frame["option_type"].iloc[0]).lower()
        return self._option_row(
            frame, pd.Timestamp(timestamp), float(bar["close"]), opt_type
        )[0]

    def get_supplemental_equity(
        self, bar: pd.Series, timestamp: datetime
    ) -> float:
        return 0.0

    def on_end(self, portfolio_value: float, positions: dict) -> None:
        return None

    def _option_row(
        self,
        df: pd.DataFrame,
        timestamp: datetime,
        spot: float,
        opt_type: str,
    ) -> tuple[float, float, float]:
        strike = float(df["strike"].iloc[0])
        expiry = self._expiry(df)
        available = df[df.index <= timestamp]
        row = available.iloc[-1] if not available.empty else None
        iv = self.default_iv
        price = delta = gamma = None
        if row is not None:
            if pd.notna(row.get("iv")):
                iv = float(row["iv"])
            if pd.notna(row.get("close")):
                price = float(row["close"])
            if pd.notna(row.get("delta")):
                delta = float(row["delta"])
            if pd.notna(row.get("gamma")):
                gamma = float(row["gamma"])
        T = max((expiry - pd.Timestamp(timestamp).date()).days, 0) / 365
        if price is None:
            price = _bs_price(
                spot, strike, T, self.risk_free_rate, iv, opt_type
            )
        if delta is None or gamma is None:
            greeks = _bs_greeks(
                spot, strike, T, self.risk_free_rate, iv, opt_type
            )
            delta = greeks["delta"] if delta is None else delta
            gamma = greeks["gamma"] if gamma is None else gamma
        return float(price), float(delta), float(gamma)

    def _build_synthetic_pair(
        self, data: pd.DataFrame
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        start = pd.Timestamp(data.index[0])
        expiry = start.date() + pd.Timedelta(days=self.target_dte)
        strike = round(float(data["close"].iloc[0]))
        suffix = pd.Timestamp(expiry).strftime("%y%m%d")
        strike_code = f"{int(strike * 1000):08d}"
        frames = []
        for opt_type, right in (("call", "C"), ("put", "P")):
            ticker = f"O:{self.ticker}{suffix}{right}{strike_code}"
            rows = []
            for ts, stock_bar in data.iterrows():
                T = max((expiry - pd.Timestamp(ts).date()).days, 0) / 365
                spot = float(stock_bar["close"])
                greeks = _bs_greeks(
                    spot, strike, T, self.risk_free_rate, self.default_iv, opt_type
                )
                rows.append(
                    {
                        "timestamp": pd.Timestamp(ts),
                        "option_ticker": ticker,
                        "strike": strike,
                        "expiration": expiry,
                        "option_type": opt_type,
                        "close": _bs_price(
                            spot,
                            strike,
                            T,
                            self.risk_free_rate,
                            self.default_iv,
                            opt_type,
                        ),
                        "iv": self.default_iv,
                        **greeks,
                    }
                )
            frames.append(pd.DataFrame(rows).set_index("timestamp"))
        return frames[0], frames[1]

    def _validate_pairs(self) -> None:
        valid = []
        for call_df, put_df in self._pairs:
            if call_df.empty or put_df.empty:
                continue
            same_strike = float(call_df["strike"].iloc[0]) == float(
                put_df["strike"].iloc[0]
            )
            same_expiry = self._expiry(call_df) == self._expiry(put_df)
            if not same_strike or not same_expiry:
                raise ValueError(
                    "A straddle requires call and put with the same strike and expiry"
                )
            valid.append((call_df.sort_index(), put_df.sort_index()))
        if not valid:
            raise ValueError("No valid option pairs available")
        self._pairs = sorted(valid, key=lambda pair: self._expiry(pair[0]))
        self._index_frames()

    @staticmethod
    def _expiry(df: pd.DataFrame) -> date:
        value = df["expiration"].iloc[0]
        return value.date() if isinstance(value, pd.Timestamp) else value

    @staticmethod
    def _position_qty(positions: dict, ticker: str) -> float:
        position = positions.get(ticker)
        if position is None:
            return 0.0
        return float(getattr(position, "quantity", position))

    def get_delta_df(self) -> pd.DataFrame:
        if not self.delta_history:
            return pd.DataFrame()
        return pd.DataFrame(self.delta_history).set_index("timestamp")

    def get_option_pnl_df(self) -> pd.DataFrame:
        if not self.option_pnl_history:
            return pd.DataFrame()
        return pd.DataFrame(self.option_pnl_history).set_index("timestamp")
