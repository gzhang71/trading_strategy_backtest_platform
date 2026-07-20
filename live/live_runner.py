"""
LiveRunner — feeds real-time IBKR bars into a BaseStrategy and executes
the returned Signals as live orders.

Bar lifecycle (ib_insync keepUpToDate=True)
-------------------------------------------
  bars[-1]  = in-progress bar (updates every few seconds)
  bars[-2]  = last completed bar (frozen once the next bar starts)

  updateEvent fires with has_new_bar=True when bars[-1] changes to a NEW
  timestamp, meaning bars[-2] is now the freshly completed bar we want to
  process.

Risk stop
---------
  On every completed bar AND after every batch of signal executions the
  runner checks RiskMonitor.check(current_equity).  If triggered:
    1. Cancel all pending orders.
    2. Flatten all open positions (if liquidate_on_stop=True).
    3. Call strategy.on_end().
    4. Disconnect from IBKR.

Dry-run mode
-----------
  Pass dry_run=True to log signals without placing any orders.
"""
from __future__ import annotations

import logging
import signal as _signal
import threading
from datetime import date, timedelta
from typing import Any

import pandas as pd

from backtest.strategy import BaseStrategy, Signal
from live.ibkr_client import IBKRClient
from live.risk_monitor import RiskMonitor, StopResult

logger = logging.getLogger(__name__)


class LiveRunner:
    """
    Parameters
    ----------
    strategy         : a concrete BaseStrategy instance (already configured)
    client           : connected IBKRClient
    risk_monitor     : initialised RiskMonitor (limits already set)
    ticker           : underlying stock symbol to trade
    bar_size         : IBKR bar size string, e.g. '1 hour', '30 mins', '1 day'
    warmup_duration  : IBKR duration string for initial history, e.g. '5 D', '10 D'
    liquidate_on_stop: flatten all positions when the risk stop fires
    dry_run          : log signals but skip actual order placement
    poll_interval_s  : how often (seconds) a background thread polls account equity
                       between bars; set 0 to disable background polling
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        client: IBKRClient,
        risk_monitor: RiskMonitor,
        ticker: str,
        bar_size: str = "1 hour",
        warmup_duration: str = "5 D",
        liquidate_on_stop: bool = True,
        dry_run: bool = False,
        poll_interval_s: int = 60,
        order_timeout_s: float = 15.0,
        max_stale_bars: int = 2,
    ):
        self.strategy = strategy
        self.client = client
        self.risk_monitor = risk_monitor
        self.ticker = ticker
        self.bar_size = bar_size
        self.warmup_duration = warmup_duration
        self.liquidate_on_stop = liquidate_on_stop
        self.dry_run = dry_run
        self.poll_interval_s = poll_interval_s
        self.order_timeout_s = order_timeout_s
        self.max_stale_bars = max_stale_bars

        self._contract: Any = None
        self._bar_history: list = []          # completed ib_insync BarData objects
        self._last_processed_ts: pd.Timestamp | None = None
        self._running = False
        self._poll_thread: threading.Thread | None = None
        self._stop_lock = threading.Lock()
        self._processed_signals: set[tuple] = set()
        self._equity_failures = 0
        self._session_date: date | None = None

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    def run(self) -> None:
        """
        Start the live loop.  Blocks until the strategy stops (either via
        risk limit, Ctrl-C, or the market closing).
        """
        # Graceful Ctrl-C handler
        _signal.signal(_signal.SIGINT, self._handle_sigint)

        logger.info("=== LiveRunner starting (dry_run=%s) ===", self.dry_run)
        if self.dry_run:
            logger.info("DRY-RUN MODE — no orders will be placed")

        # 1. Initialise risk monitor with current account value
        start_equity = self.client.get_net_liquidation()
        self.risk_monitor.initialize(start_equity)
        logger.info(
            "Risk monitor initialised | start equity $%.2f | "
            "stop at -$%.2f or -%.1f%%",
            start_equity,
            self.risk_monitor.max_loss_dollars,
            self.risk_monitor.max_loss_pct,
        )

        # 2. Resolve the contract
        self._contract = self.client.qualify_stock(self.ticker)

        # 3. Fetch warm-up history + subscribe to live updates
        logger.info(
            "Requesting %s bars (%s) for %s …",
            self.bar_size, self.warmup_duration, self.ticker,
        )
        bar_list = self.client.request_bars(
            self._contract,
            duration=self.warmup_duration,
            bar_size=self.bar_size,
            keep_up_to_date=True,
        )

        # Seed history with completed bars (exclude the in-progress last bar)
        self._bar_history = list(bar_list[:-1])
        warmup_df = IBKRClient.bars_to_dataframe(self._bar_history)
        logger.info("Loaded %d warm-up bars", len(self._bar_history))

        # 4. Initialise strategy with warm-up data
        self.strategy.on_start(warmup_df, start_equity)
        self.strategy.reconcile_positions(self._live_positions())
        self._session_date = date.today()

        # 5. Wire up the live bar event
        bar_list.updateEvent += self._on_bar_update

        # Mark running before any worker/event can observe the state.
        self._running = True

        # 6. Start background equity poll (catches intraday spikes between bars)
        if self.poll_interval_s > 0:
            self._start_poll_thread()

        # 7. Run the ib_insync event loop (blocks here)
        logger.info("Live loop started — waiting for bars …")
        self.client.ib.run()

    # ------------------------------------------------------------------
    # Bar update callback (called by ib_insync on every bar change)
    # ------------------------------------------------------------------

    def _on_bar_update(self, bars, has_new_bar: bool) -> None:
        if not self._running or not has_new_bar:
            return   # in-progress bar update, not a new completed bar

        if len(bars) < 2:
            return   # need at least one completed bar

        completed_bar = bars[-2]
        ts = pd.Timestamp(completed_bar.date)
        if self._bar_is_stale(ts):
            logger.error("Ignoring stale completed bar: %s", ts)
            return

        if ts == self._last_processed_ts:
            return   # guard against duplicate events
        self._last_processed_ts = ts

        # ── Risk check before processing ───────────────────────────────
        current_equity = self._safe_get_equity()
        session_date = ts.date()
        if session_date != self._session_date:
            self.risk_monitor.initialize(current_equity)
            self._session_date = session_date
            logger.info(
                "New trading session: risk baseline reset to $%.2f",
                current_equity,
            )
        stop = self.risk_monitor.check(current_equity)
        logger.info(
            "[%s] %s", ts.strftime("%H:%M"), self.risk_monitor.status_line(current_equity)
        )
        if stop.triggered:
            self._trigger_stop(stop)
            return

        # ── Build pandas objects for the strategy ──────────────────────
        self._bar_history.append(completed_bar)
        historical_df = IBKRClient.bars_to_dataframe(self._bar_history)
        current_bar_series = historical_df.iloc[-1]

        # ── Call strategy ───────────────────────────────────────────────
        try:
            signals = self.strategy.on_bar(
                timestamp=ts,
                current_bar=current_bar_series,
                historical_data=historical_df,
                portfolio_value=current_equity,
                positions=self._live_positions(),
            )
        except Exception as exc:
            logger.error("Strategy error on bar %s: %s", ts, exc, exc_info=True)
            return

        # ── Execute signals ─────────────────────────────────────────────
        if signals:
            self._execute_signals(signals)

            # Risk check after trades settle
            post_equity = self._safe_get_equity()
            stop = self.risk_monitor.check(post_equity)
            if stop.triggered:
                self._trigger_stop(stop)

    # ------------------------------------------------------------------
    # Signal execution
    # ------------------------------------------------------------------

    def _execute_signals(self, signals: list[Signal]) -> None:
        if (
            not self.dry_run
            and hasattr(self.client, "is_market_open")
            and not self.client.is_market_open(self._contract)
        ):
            logger.warning(
                "Market is outside liquid hours; signal batch was not submitted"
            )
            return
        for sig in signals:
            if sig.action == "HOLD":
                # Honour adjust_cash metadata (e.g. option premium tracking)
                if "adjust_cash" in sig.metadata:
                    logger.info(
                        "Cash adjustment noted: $%.2f (not applied in live mode)",
                        sig.metadata["adjust_cash"],
                    )
                continue

            if sig.quantity <= 0:
                continue

            qty = int(sig.quantity)
            action = sig.action   # 'BUY' or 'SELL'
            signal_key = (
                pd.Timestamp(sig.timestamp),
                sig.ticker,
                action,
                qty,
                sig.order_type,
                sig.limit_price,
            )
            if signal_key in self._processed_signals:
                logger.warning("Duplicate signal suppressed: %s", signal_key)
                continue

            log_prefix = "[DRY-RUN] " if self.dry_run else ""
            logger.info(
                "%s%s %d %s @ %s (asset_type=%s)",
                log_prefix, action, qty, sig.ticker,
                sig.order_type
                + (f" lmt={sig.limit_price}" if sig.limit_price else ""),
                sig.asset_type,
            )

            if self.dry_run:
                self._processed_signals.add(signal_key)
                continue

            try:
                contract = self._resolve_signal_contract(sig)
                if sig.order_type == "MARKET":
                    trade = self.client.place_market_order(
                        contract, action, qty
                    )
                elif sig.order_type == "LIMIT" and sig.limit_price:
                    trade = self.client.place_limit_order(
                        contract, action, qty, sig.limit_price
                    )
                else:
                    logger.warning("Unrecognised order_type '%s'; skipped", sig.order_type)
                    continue
                status = self.client.wait_for_order(
                    trade, self.order_timeout_s
                )
                if status == "Filled":
                    self._processed_signals.add(signal_key)
                    logger.info("Order filled: %s", signal_key)
                else:
                    logger.error(
                        "Order did not fill (status=%s): %s",
                        status,
                        signal_key,
                    )
            except Exception as exc:
                logger.error(
                    "Order placement failed (%s %d %s): %s",
                    action, qty, sig.ticker, exc,
                )

    def _resolve_signal_contract(self, sig: Signal):
        """Return the correct IBKR contract for a signal."""
        if sig.asset_type == "OPTION" and sig.metadata.get("option_ticker"):
            # Decode Polygon option ticker  O:SPY230120C00400000
            opt = sig.metadata["option_ticker"]
            return self._decode_option_contract(opt)
        # Default: stock contract for the runner's primary ticker
        return self._contract

    def _decode_option_contract(self, polygon_ticker: str):
        """
        Parse a Polygon-format option ticker and qualify an IBKR Option contract.
        Format: O:{SYMBOL}{YYMMDD}{C|P}{8-digit-strike*1000}
        """
        import re
        m = re.match(
            r"O:([A-Z]+)(\d{6})([CP])(\d{8})",
            polygon_ticker,
        )
        if not m:
            raise ValueError(f"Cannot parse option ticker: {polygon_ticker}")
        symbol, yymmdd, right, strike_raw = m.groups()
        expiry = "20" + yymmdd                      # YYYYMMDD
        strike = int(strike_raw) / 1000.0
        right_full = "C" if right == "C" else "P"
        return self.client.qualify_option(symbol, expiry, strike, right_full)

    # ------------------------------------------------------------------
    # Risk stop
    # ------------------------------------------------------------------

    def _trigger_stop(self, stop: StopResult) -> None:
        if not self._stop_lock.acquire(blocking=False):
            return
        try:
            if not self._running:
                return
            self._running = False
            logger.warning(
                "\n"
                "╔══════════════════════════════════════════════╗\n"
                "║              *** RISK STOP ***               ║\n"
                "╠══════════════════════════════════════════════╣\n"
                "║  %s\n"
                "║  Daily P&L : $%.2f  (%.2f%%)\n"
                "╚══════════════════════════════════════════════╝",
                stop.reason,
                stop.daily_pnl,
                stop.daily_pnl_pct,
            )

            if not self.dry_run:
                logger.info("Cancelling all open orders …")
                self.client.cancel_all_orders()

                if self.liquidate_on_stop:
                    logger.info("Flattening all positions …")
                    flattened = self.client.flatten_all_positions()
                    if not flattened:
                        logger.critical(
                            "Risk stop could not confirm a flat account; "
                            "manual action required"
                        )

            final_equity = self._safe_get_equity()
            self.strategy.on_end(final_equity, self._live_positions())

            logger.info("Disconnecting from IBKR …")
            self.client.ib.disconnect()
        finally:
            self._stop_lock.release()

    # ------------------------------------------------------------------
    # Background equity polling (catches spikes between bar completions)
    # ------------------------------------------------------------------

    def _start_poll_thread(self) -> None:
        def _poll():
            import time
            while self._running:
                time.sleep(self.poll_interval_s)
                if not self._running:
                    break
                equity = self._safe_get_equity()
                stop = self.risk_monitor.check(equity)
                if stop.triggered:
                    logger.warning("Risk stop triggered by background poll")
                    self._trigger_stop(stop)
                    break

        self._poll_thread = threading.Thread(target=_poll, daemon=True, name="equity-poll")
        self._poll_thread.start()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _safe_get_equity(self) -> float:
        try:
            equity = self.client.get_net_liquidation()
            self._equity_failures = 0
            return equity
        except Exception as exc:
            self._equity_failures += 1
            logger.error("Failed to fetch equity: %s", exc)
            if self._equity_failures >= 3:
                logger.critical(
                    "Three consecutive equity failures; stopping order generation"
                )
                self._running = False
            return self.risk_monitor.start_equity or 0.0

    def _live_positions(self) -> dict[str, Any]:
        """Return current IBKR positions using the strategy position protocol."""
        try:
            return self.client.get_positions()
        except Exception:
            return {}

    def _bar_is_stale(self, timestamp: pd.Timestamp) -> bool:
        now = pd.Timestamp.now(tz=timestamp.tz)
        age = now - timestamp
        size = self.bar_size.lower()
        if "day" in size:
            allowed = timedelta(days=max(self.max_stale_bars, 1) + 1)
        elif "hour" in size:
            allowed = timedelta(hours=max(self.max_stale_bars, 1) + 1)
        elif "min" in size:
            try:
                minutes = int(size.split()[0])
            except (ValueError, IndexError):
                minutes = 1
            allowed = timedelta(minutes=minutes * (self.max_stale_bars + 1))
        else:
            return False
        return age > allowed

    def _handle_sigint(self, sig, frame) -> None:
        logger.info("Ctrl-C received — stopping gracefully …")
        self._running = False
        if not self.dry_run:
            self.client.cancel_all_orders()
        self.strategy.on_end(self._safe_get_equity(), self._live_positions())
        self.client.disconnect()
        raise SystemExit(0)
