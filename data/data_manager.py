from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pandas as pd
from sqlalchemy.orm import Session

from data.polygon_client import PolygonClient
from database.connection import get_session
from database.models import (
    DataIngestion,
    OptionContract,
    OptionPrice,
    StockPrice,
    Ticker,
)


class DataManager:
    def __init__(self):
        self.client = PolygonClient()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _utc_naive_from_ms(milliseconds: int) -> datetime:
        return datetime.fromtimestamp(
            milliseconds / 1000, tz=UTC
        ).replace(tzinfo=None)

    @staticmethod
    def _date_bounds(from_date: str, to_date: str) -> tuple[datetime, datetime]:
        start = datetime.fromisoformat(from_date)
        end = datetime.fromisoformat(to_date) + timedelta(days=1)
        return start, end

    @staticmethod
    def _as_utc_index(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        index = pd.DatetimeIndex(df.index)
        df.index = (
            index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
        )
        return df

    def _get_or_create_ticker(self, session: Session, symbol: str) -> Ticker:
        ticker = session.query(Ticker).filter_by(symbol=symbol).first()
        if not ticker:
            details = self.client.get_ticker_details(symbol)
            ticker = Ticker(
                symbol=symbol,
                name=details.get("name", symbol),
                asset_type=details.get("type", "stock").lower(),
            )
            session.add(ticker)
            session.flush()
        return ticker

    # ------------------------------------------------------------------
    # Stock prices
    # ------------------------------------------------------------------

    def fetch_and_store_stock_prices(
        self,
        symbol: str,
        from_date: str,
        to_date: str,
        multiplier: int = 1,
        timespan: str = "hour",
    ) -> int:
        bars = self.client.get_stock_aggregates(
            symbol, from_date, to_date, multiplier, timespan
        )
        if not bars:
            print(f"No stock bars returned for {symbol}")
            return 0

        count = 0
        with get_session() as session:
            ticker = self._get_or_create_ticker(session, symbol)
            timestamps = [
                self._utc_naive_from_ms(bar["t"]) for bar in bars
            ]
            existing = {
                row[0]
                for row in session.query(StockPrice.timestamp)
                .filter(
                    StockPrice.ticker_id == ticker.id,
                    StockPrice.timespan == timespan,
                    StockPrice.timestamp.in_(timestamps),
                )
                .all()
            }
            for bar, ts in zip(bars, timestamps, strict=True):
                if ts not in existing:
                    session.add(
                        StockPrice(
                            ticker_id=ticker.id,
                            timestamp=ts,
                            timespan=timespan,
                            open=bar.get("o"),
                            high=bar.get("h"),
                            low=bar.get("l"),
                            close=bar.get("c"),
                            volume=bar.get("v"),
                            vwap=bar.get("vw"),
                        )
                    )
                    count += 1
            session.add(
                DataIngestion(
                    provider="polygon",
                    symbol=symbol,
                    data_type="stock",
                    from_date=date.fromisoformat(from_date),
                    to_date=date.fromisoformat(to_date),
                    timespan=f"{multiplier} {timespan}",
                    adjusted="true",
                    rows_received=len(bars),
                    rows_inserted=count,
                )
            )
        print(f"Inserted {count} new stock bars for {symbol}")
        return count

    def get_stock_prices(
        self,
        symbol: str,
        from_date: str,
        to_date: str,
        timespan: str = "hour",
    ) -> pd.DataFrame:
        with get_session() as session:
            ticker = session.query(Ticker).filter_by(symbol=symbol).first()
            if not ticker:
                return pd.DataFrame()

            start, end = self._date_bounds(from_date, to_date)
            rows = (
                session.query(StockPrice)
                .filter(
                    StockPrice.ticker_id == ticker.id,
                    StockPrice.timespan == timespan,
                    StockPrice.timestamp >= start,
                    StockPrice.timestamp < end,
                )
                .order_by(StockPrice.timestamp)
                .all()
            )

            if not rows:
                return pd.DataFrame()

            result = pd.DataFrame(
                [
                    {
                        "timestamp": r.timestamp,
                        "open": r.open,
                        "high": r.high,
                        "low": r.low,
                        "close": r.close,
                        "volume": r.volume,
                        "vwap": r.vwap,
                    }
                    for r in rows
                ]
            ).set_index("timestamp")
            return self._as_utc_index(result)

    def get_or_fetch_stock_prices(
        self,
        symbol: str,
        from_date: str,
        to_date: str,
        timespan: str = "hour",
    ) -> pd.DataFrame:
        """
        Return stock prices from DB if available; otherwise fetch directly
        from Polygon without persisting. Useful for loading benchmark data.
        """
        df = self.get_stock_prices(symbol, from_date, to_date, timespan)
        if not df.empty:
            return df

        bars = self.client.get_stock_aggregates(symbol, from_date, to_date, timespan=timespan)
        if not bars:
            return pd.DataFrame()

        result = pd.DataFrame(
            [
                {
                    "timestamp": self._utc_naive_from_ms(b["t"]),
                    "open": b.get("o"),
                    "high": b.get("h"),
                    "low": b.get("l"),
                    "close": b.get("c"),
                    "volume": b.get("v"),
                    "vwap": b.get("vw"),
                }
                for b in bars
            ]
        ).set_index("timestamp")
        return self._as_utc_index(result)

    # ------------------------------------------------------------------
    # Option prices
    # ------------------------------------------------------------------

    def fetch_and_store_option_prices(
        self,
        underlying: str,
        from_date: str,
        to_date: str,
        expiry_from: str = None,
        expiry_to: str = None,
        strike_pct_range: float = 0.10,
    ) -> int:
        """
        Fetch ATM-ish options (within strike_pct_range of current price)
        and persist their daily OHLCV bars.
        """
        # Use the first stock bar to estimate ATM strike range
        ref_bars = self.client.get_stock_aggregates(underlying, from_date, from_date, timespan="day")
        ref_price = ref_bars[0]["c"] if ref_bars else None

        strike_gte = ref_price * (1 - strike_pct_range) if ref_price else None
        strike_lte = ref_price * (1 + strike_pct_range) if ref_price else None

        expiry_from = expiry_from or from_date
        expiry_to = expiry_to or to_date

        contracts = self.client.get_option_contracts(
            underlying,
            expiration_date_gte=expiry_from,
            expiration_date_lte=expiry_to,
            strike_price_gte=strike_gte,
            strike_price_lte=strike_lte,
        )
        print(f"Found {len(contracts)} option contracts for {underlying}")

        total = 0
        with get_session() as session:
            underlying_ticker = self._get_or_create_ticker(session, underlying)

            for c in contracts:
                opt_ticker = c["ticker"]
                contract = (
                    session.query(OptionContract)
                    .filter_by(option_ticker=opt_ticker)
                    .first()
                )
                if not contract:
                    exp_date = datetime.strptime(c["expiration_date"], "%Y-%m-%d").date()
                    contract = OptionContract(
                        ticker_id=underlying_ticker.id,
                        option_ticker=opt_ticker,
                        strike_price=c["strike_price"],
                        expiration_date=exp_date,
                        option_type=c["contract_type"],
                        shares_per_contract=c.get("shares_per_contract", 100),
                    )
                    session.add(contract)
                    session.flush()

                bars = self.client.get_option_aggregates(
                    opt_ticker, from_date, to_date
                )
                timestamps = [
                    self._utc_naive_from_ms(bar["t"]) for bar in bars
                ]
                existing = {
                    row[0]
                    for row in session.query(OptionPrice.timestamp)
                    .filter(
                        OptionPrice.contract_id == contract.id,
                        OptionPrice.timestamp.in_(timestamps),
                    )
                    .all()
                }
                for bar, ts in zip(bars, timestamps, strict=True):
                    if ts not in existing:
                        session.add(
                            OptionPrice(
                                contract_id=contract.id,
                                timestamp=ts,
                                open=bar.get("o"),
                                high=bar.get("h"),
                                low=bar.get("l"),
                                close=bar.get("c"),
                                volume=bar.get("v"),
                            )
                        )
                        total += 1

            session.add(
                DataIngestion(
                    provider="polygon",
                    symbol=underlying,
                    data_type="options",
                    from_date=date.fromisoformat(from_date),
                    to_date=date.fromisoformat(to_date),
                    timespan="1 day",
                    adjusted="false",
                    rows_received=total,
                    rows_inserted=total,
                )
            )

        print(f"Inserted {total} option price bars for {underlying}")
        return total

    def get_option_prices(
        self,
        underlying: str,
        from_date: str,
        to_date: str,
        option_type: str = None,
    ) -> pd.DataFrame:
        with get_session() as session:
            ticker = session.query(Ticker).filter_by(symbol=underlying).first()
            if not ticker:
                return pd.DataFrame()

            start, end = self._date_bounds(from_date, to_date)
            q = (
                session.query(OptionPrice, OptionContract)
                .join(OptionContract, OptionPrice.contract_id == OptionContract.id)
                .filter(
                    OptionContract.ticker_id == ticker.id,
                    OptionPrice.timestamp >= start,
                    OptionPrice.timestamp < end,
                )
            )
            if option_type:
                q = q.filter(OptionContract.option_type == option_type)

            rows = q.order_by(OptionPrice.timestamp).all()
            if not rows:
                return pd.DataFrame()

            result = pd.DataFrame(
                [
                    {
                        "timestamp": p.timestamp,
                        "option_ticker": c.option_ticker,
                        "strike": c.strike_price,
                        "expiration": c.expiration_date,
                        "option_type": c.option_type,
                        "open": p.open,
                        "high": p.high,
                        "low": p.low,
                        "close": p.close,
                        "volume": p.volume,
                        "iv": p.implied_volatility,
                        "delta": p.delta,
                        "gamma": p.gamma,
                        "theta": p.theta,
                        "vega": p.vega,
                    }
                    for p, c in rows
                ]
            ).set_index("timestamp")
            return self._as_utc_index(result)

    def get_atm_options(
        self,
        underlying: str,
        ref_date: date,
        target_dte: int = 30,
        strike_band: float = 0.05,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """
        Return (call_df, put_df) for the closest-to-ATM straddle
        with expiry nearest to target_dte days from ref_date.
        Each DataFrame is indexed by timestamp with OHLCV + greeks.
        """
        pairs = self.get_atm_option_pairs(
            underlying=underlying,
            ref_date=ref_date,
            target_dte=target_dte,
            strike_band=strike_band,
            max_pairs=1,
        )
        return pairs[0] if pairs else (pd.DataFrame(), pd.DataFrame())

    def get_atm_option_pairs(
        self,
        underlying: str,
        ref_date: date,
        target_dte: int = 30,
        strike_band: float = 0.05,
        max_pairs: int = 12,
    ) -> list[tuple[pd.DataFrame, pd.DataFrame]]:
        """Return paired call/put frames sharing strike and expiry."""
        target_expiry = ref_date + timedelta(days=target_dte)

        with get_session() as session:
            ticker = session.query(Ticker).filter_by(symbol=underlying).first()
            if not ticker:
                return []

            # Find the ref-date stock close to determine ATM strike
            ref_stock = (
                session.query(StockPrice)
                .filter(
                    StockPrice.ticker_id == ticker.id,
                    StockPrice.timestamp >= ref_date,
                )
                .order_by(StockPrice.timestamp)
                .first()
            )
            if not ref_stock:
                return []
            atm_price = ref_stock.close

            # Find all contracts within strike_band of ATM, closest expiry
            contracts = (
                session.query(OptionContract)
                .filter(
                    OptionContract.ticker_id == ticker.id,
                    OptionContract.strike_price >= atm_price * (1 - strike_band),
                    OptionContract.strike_price <= atm_price * (1 + strike_band),
                )
                .all()
            )

            def _prices_df(contract: OptionContract | None) -> pd.DataFrame:
                if not contract:
                    return pd.DataFrame()
                rows = (
                    session.query(OptionPrice)
                    .filter_by(contract_id=contract.id)
                    .order_by(OptionPrice.timestamp)
                    .all()
                )
                result = pd.DataFrame(
                    [
                        {
                            "timestamp": r.timestamp,
                            "option_ticker": contract.option_ticker,
                            "strike": contract.strike_price,
                            "expiration": contract.expiration_date,
                            "option_type": contract.option_type,
                            "open": r.open,
                            "high": r.high,
                            "low": r.low,
                            "close": r.close,
                            "volume": r.volume,
                            "iv": r.implied_volatility,
                            "delta": r.delta,
                            "gamma": r.gamma,
                            "theta": r.theta,
                            "vega": r.vega,
                        }
                        for r in rows
                    ]
                ).set_index("timestamp") if rows else pd.DataFrame()
                return self._as_utc_index(result)

            grouped: dict[tuple[date, float], dict[str, OptionContract]] = {}
            for contract in contracts:
                if contract.expiration_date < ref_date:
                    continue
                key = (contract.expiration_date, contract.strike_price)
                grouped.setdefault(key, {})[contract.option_type] = contract
            paired = [
                (key, sides["call"], sides["put"])
                for key, sides in grouped.items()
                if "call" in sides and "put" in sides
            ]
            paired.sort(
                key=lambda item: (
                    abs((item[0][0] - target_expiry).days),
                    abs(item[0][1] - atm_price),
                    item[0][0],
                )
            )
            result = []
            for _, call_contract, put_contract in paired[:max_pairs]:
                call_df = _prices_df(call_contract)
                put_df = _prices_df(put_contract)
                if not call_df.empty and not put_df.empty:
                    result.append((call_df, put_df))
            return result
