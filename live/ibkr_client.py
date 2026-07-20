"""
Interactive Brokers API client (built on ib_insync).

Handles connection management, contract qualification, order placement,
account queries, and emergency position liquidation.

TWS / IB Gateway ports
-----------------------
  TWS paper trading  : 7497  (default here — safest starting point)
  TWS live trading   : 7496
  IB Gateway paper   : 4002
  IB Gateway live    : 4001

Requirements
------------
  pip install ib_insync
  TWS or IB Gateway must be running with the API enabled and the
  client IP whitelisted (127.0.0.1 for local).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BrokerPosition:
    ticker: str
    quantity: float
    avg_cost: float
    asset_type: str
    contract_multiplier: float = 1.0
    contract: object = None


class IBKRClient:
    """
    Parameters
    ----------
    host      : TWS / Gateway host (default '127.0.0.1')
    port      : API port (default 7497 = TWS paper)
    client_id : unique integer per connection; use different IDs for
                parallel sessions (default 1)
    timeout   : connection timeout in seconds (default 10)
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 7497,
        client_id: int = 1,
        timeout: int = 10,
    ):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.timeout = timeout
        self._ib: Any = None     # ib_insync.IB, created lazily on connect()
        self._contracts: dict[str, object] = {}   # cache: symbol → Contract
        self._contract_details: dict[int, Any] = {}

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def connect(self) -> None:
        from ib_insync import IB, util
        util.logToConsole(logging.WARNING)   # suppress ib_insync noise
        self._ib = IB()
        self._ib.connect(self.host, self.port, clientId=self.client_id,
                         timeout=self.timeout)
        logger.info(
            "Connected to IBKR %s:%d (clientId=%d)", self.host, self.port, self.client_id
        )

    def disconnect(self) -> None:
        if self._ib and self._ib.isConnected():
            self._ib.disconnect()
            logger.info("Disconnected from IBKR")

    @property
    def ib(self):
        """Expose the raw ib_insync.IB object for event subscriptions."""
        if self._ib is None:
            raise RuntimeError("Not connected — call connect() first")
        return self._ib

    # ------------------------------------------------------------------
    # Contract resolution
    # ------------------------------------------------------------------

    def qualify_stock(self, symbol: str, exchange: str = "SMART",
                      currency: str = "USD") -> object:
        from ib_insync import Stock
        if symbol in self._contracts:
            return self._contracts[symbol]
        contract = Stock(symbol, exchange, currency)
        self._ib.qualifyContracts(contract)
        self._contracts[symbol] = contract
        logger.info("Qualified stock contract: %s", contract)
        return contract

    def qualify_option(
        self,
        symbol: str,
        expiry: str,       # 'YYYYMMDD'
        strike: float,
        right: str,        # 'C' or 'P'
        exchange: str = "SMART",
        currency: str = "USD",
    ) -> object:
        from ib_insync import Option
        key = f"{symbol}_{expiry}_{strike}_{right}"
        if key in self._contracts:
            return self._contracts[key]
        contract = Option(symbol, expiry, strike, right, exchange, currency=currency)
        self._ib.qualifyContracts(contract)
        self._contracts[key] = contract
        logger.info("Qualified option contract: %s", contract)
        return contract

    # ------------------------------------------------------------------
    # Account queries
    # ------------------------------------------------------------------

    def get_net_liquidation(self) -> float:
        """Return current account Net Liquidation Value in base currency."""
        summary = self._ib.accountSummary()
        for item in summary:
            if item.tag == "NetLiquidation" and item.currency == "BASE":
                return float(item.value)
        # fallback: first NetLiquidation entry regardless of currency
        for item in summary:
            if item.tag == "NetLiquidation":
                return float(item.value)
        raise RuntimeError("Could not retrieve NetLiquidation from account summary")

    def get_positions(self) -> dict[str, BrokerPosition]:
        """Return broker-neutral position objects keyed by tradable identifier."""
        result = {}
        for pos in self._ib.positions():
            contract = pos.contract
            is_option = getattr(contract, "secType", "") == "OPT"
            key = (
                self._option_polygon_ticker(contract)
                if is_option
                else contract.symbol
            )
            result[key] = BrokerPosition(
                ticker=key,
                quantity=float(pos.position),
                avg_cost=float(pos.avgCost),
                asset_type="OPTION" if is_option else "STOCK",
                contract_multiplier=float(
                    getattr(contract, "multiplier", 1) or 1
                ),
                contract=contract,
            )
        return result

    # ------------------------------------------------------------------
    # Order placement
    # ------------------------------------------------------------------

    def place_market_order(
        self, contract, action: str, quantity: int
    ) -> object:
        """Place a market order.  action = 'BUY' | 'SELL'."""
        from ib_insync import MarketOrder
        if quantity <= 0:
            raise ValueError(f"quantity must be positive, got {quantity}")
        order = MarketOrder(action, quantity)
        trade = self._ib.placeOrder(contract, order)
        logger.info(
            "Market order placed: %s %d %s", action, quantity, contract.symbol
        )
        return trade

    def place_limit_order(
        self, contract, action: str, quantity: int, limit_price: float
    ) -> object:
        """Place a limit order.  action = 'BUY' | 'SELL'."""
        from ib_insync import LimitOrder
        if quantity <= 0:
            raise ValueError(f"quantity must be positive, got {quantity}")
        order = LimitOrder(action, quantity, limit_price)
        trade = self._ib.placeOrder(contract, order)
        logger.info(
            "Limit order placed: %s %d %s @ %.4f",
            action, quantity, contract.symbol, limit_price,
        )
        return trade

    def wait_for_order(self, trade, timeout: float = 15.0) -> str:
        """Wait for a terminal IBKR order state and return its status."""
        deadline = time.monotonic() + timeout
        terminal = {"Filled", "Cancelled", "ApiCancelled", "Inactive"}
        while time.monotonic() < deadline:
            status = str(trade.orderStatus.status)
            if status in terminal:
                return status
            self._ib.sleep(0.1)
        return str(trade.orderStatus.status or "TimedOut")

    def is_market_open(self, contract, at: datetime | None = None) -> bool:
        """Check IBKR's liquid-hours schedule for the contract."""
        contract_id = int(getattr(contract, "conId", 0))
        details = self._contract_details.get(contract_id)
        if details is None:
            matches = self._ib.reqContractDetails(contract)
            if not matches:
                return False
            details = matches[0]
            self._contract_details[contract_id] = details
        try:
            timezone = ZoneInfo(details.timeZoneId)
        except (KeyError, ValueError):
            timezone = ZoneInfo("America/New_York")
        current = at or datetime.now(timezone)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone)
        else:
            current = current.astimezone(timezone)
        date_key = current.strftime("%Y%m%d")
        for session in str(details.liquidHours).split(";"):
            if not session.startswith(f"{date_key}:"):
                continue
            hours = session.split(":", 1)[1]
            if hours == "CLOSED":
                return False
            for window in hours.split(","):
                start_text, end_text = window.split("-")
                start = datetime.strptime(
                    date_key + start_text, "%Y%m%d%H%M"
                ).replace(tzinfo=timezone)
                end = datetime.strptime(
                    date_key + end_text[-4:], "%Y%m%d%H%M"
                ).replace(tzinfo=timezone)
                if start <= current <= end:
                    return True
        return False

    # ------------------------------------------------------------------
    # Risk-stop helpers
    # ------------------------------------------------------------------

    def cancel_all_orders(self) -> None:
        """Cancel every open order on the account."""
        open_trades = self._ib.openTrades()
        for trade in open_trades:
            self._ib.cancelOrder(trade.order)
        self._ib.sleep(0.5)   # give TWS time to process cancellations
        logger.info("Cancelled %d open order(s)", len(open_trades))

    def flatten_all_positions(self, timeout: float = 30.0) -> bool:
        """
        Market-sell every long position, market-buy back every short.
        Used on a risk-stop to ensure flat book before disconnecting.
        """
        positions = self._ib.positions()
        trades = []
        for pos in positions:
            if pos.position == 0:
                continue
            action = "SELL" if pos.position > 0 else "BUY"
            qty = abs(int(pos.position))
            try:
                trades.append(
                    self.place_market_order(pos.contract, action, qty)
                )
                logger.info(
                    "Flatten: %s %d %s", action, qty, pos.contract.symbol
                )
            except Exception as exc:
                logger.error("Failed to flatten %s: %s", pos.contract.symbol, exc)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not any(p.position for p in self._ib.positions()):
                return True
            self._ib.sleep(0.25)
        logger.error("Position flatten timed out; positions remain open")
        return False

    # ------------------------------------------------------------------
    # Historical / live bar data
    # ------------------------------------------------------------------

    def request_bars(
        self,
        contract,
        duration: str = "5 D",
        bar_size: str = "1 hour",
        what_to_show: str = "TRADES",
        use_rth: bool = True,
        keep_up_to_date: bool = False,
    ):
        """
        Request historical bars with optional live updates.

        Returns a ib_insync BarDataList.  When keep_up_to_date=True the list
        updates in place and fires barDataList.updateEvent on each change.
        """
        bars = self._ib.reqHistoricalData(
            contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=use_rth,
            formatDate=1,
            keepUpToDate=keep_up_to_date,
        )
        return bars

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    @staticmethod
    def bars_to_dataframe(bars) -> pd.DataFrame:
        """Convert a ib_insync BarDataList to a timestamp-indexed DataFrame."""
        if not bars:
            return pd.DataFrame()
        return pd.DataFrame(
            [
                {
                    "timestamp": pd.Timestamp(b.date),
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                }
                for b in bars
            ]
        ).set_index("timestamp")

    @staticmethod
    def _option_polygon_ticker(contract) -> str:
        expiry = str(contract.lastTradeDateOrContractMonth)[:8]
        right = str(contract.right)[0].upper()
        strike = f"{int(round(float(contract.strike) * 1000)):08d}"
        return f"O:{contract.symbol}{expiry[2:]}{right}{strike}"
