#!/usr/bin/env python3
"""
Launch a strategy in live mode via the Interactive Brokers API.

Prerequisites
-------------
1. Install TWS (Trader Workstation) or IB Gateway from interactivebrokers.com.
2. Enable the API in TWS:  File → Global Configuration → API → Settings
     ✓ Enable ActiveX and Socket Clients
     Socket port: 7497 (paper) or 7496 (live)
     ✓ Allow connections from localhost (127.0.0.1)
3. Log in to TWS / IB Gateway and leave it running.
4. Fill in .env with your DB credentials and POLYGON_API_KEY.

Usage — Bollinger Band (paper trading, default)
-----------------------------------------------
  python scripts/run_live.py \\
      --strategy bollinger_band \\
      --ticker AAPL \\
      --max-loss-dollars 500 \\
      --max-loss-pct 2.0

Usage — Gamma Scalping
-----------------------
  # Fetch options data first:
  python scripts/fetch_data.py --ticker SPY --from 2024-01-01 --to 2024-06-30 --type options

  python scripts/run_live.py \\
      --strategy gamma_scalping \\
      --ticker SPY \\
      --target-dte 30 \\
      --max-loss-dollars 1000 \\
      --max-loss-pct 3.0

Dry-run (log signals, no orders placed)
----------------------------------------
  python scripts/run_live.py --strategy bollinger_band --ticker AAPL \\
      --max-loss-dollars 500 --max-loss-pct 2.0 --dry-run

Safety notes
------------
• The default port (7497) is TWS PAPER trading.  Pass --port 7496 or
  --port 4001 only when you are ready for live execution.
• The --liquidate-on-stop flag (default ON) sends market orders to flatten
  all positions when the daily loss limit fires.  Use --no-liquidate to
  skip this if you prefer to manage positions manually after a stop.
"""
import argparse
import logging
import os
import sys
from datetime import date

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from live.ibkr_client import IBKRClient
from live.live_runner import LiveRunner
from live.risk_monitor import RiskMonitor


def _build_strategy(args, dm):
    """Instantiate and return the requested strategy."""
    if args.strategy == "bollinger_band":
        from strategies.bollinger_band import BollingerBandStrategy
        return BollingerBandStrategy(
            params={
                "ticker": args.ticker,
                "window": args.bb_window,
                "num_std": args.bb_std,
                "position_size_pct": args.position_size,
                "stop_loss_pct": args.stop_loss_pct if args.stop_loss_pct > 0 else None,
            }
        )

    if args.strategy == "gamma_scalping":

        from strategies.gamma_scalping import GammaScalpingStrategy

        # Load ATM options from DB for the strategy's start date
        ref_date = date.today()
        option_pairs = dm.get_atm_option_pairs(
            underlying=args.ticker,
            ref_date=ref_date,
            target_dte=args.target_dte,
        )
        call_df, put_df = (
            option_pairs[0]
            if option_pairs
            else (pd.DataFrame(), pd.DataFrame())
        )
        if call_df.empty or put_df.empty:
            logging.warning(
                "No options data found in DB for %s (target DTE=%d). "
                "Falling back to Black-Scholes simulation with IV=%.2f. "
                "Run: python scripts/fetch_data.py --ticker %s --type options "
                "for real greeks.",
                args.ticker, args.target_dte, args.default_iv, args.ticker,
            )

        return GammaScalpingStrategy(
            params={
                "ticker": args.ticker,
                "target_dte": args.target_dte,
                "hedge_threshold": args.hedge_threshold,
                "contracts": args.contracts,
                "call_df": call_df,
                "put_df": put_df,
                "option_pairs": option_pairs,
                "default_iv": args.default_iv,
                "roll_dte": args.roll_dte,
            }
        )

    raise ValueError(f"Unknown strategy: {args.strategy!r}")


def main():
    parser = argparse.ArgumentParser(
        description="Run a trading strategy live via Interactive Brokers",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    # ── Strategy selection ──────────────────────────────────────────────
    parser.add_argument(
        "--strategy",
        required=True,
        choices=["bollinger_band", "gamma_scalping"],
        help="Strategy to run",
    )
    parser.add_argument("--ticker", required=True, help="Underlying symbol, e.g. AAPL")

    # ── IBKR connection ─────────────────────────────────────────────────
    parser.add_argument("--host", default="127.0.0.1", help="TWS / IB Gateway host")
    parser.add_argument(
        "--port",
        type=int,
        default=7497,
        help="API port (7497=TWS paper, 7496=TWS live, 4002=Gateway paper, 4001=Gateway live)",
    )
    parser.add_argument("--client-id", type=int, default=1, help="IBKR client ID")

    # ── Risk limits ─────────────────────────────────────────────────────
    parser.add_argument(
        "--max-loss-dollars",
        type=float,
        required=True,
        help="Stop strategy when daily loss exceeds this amount in USD",
    )
    parser.add_argument(
        "--max-loss-pct",
        type=float,
        required=True,
        help="Stop strategy when daily loss exceeds this %% of starting equity",
    )
    parser.add_argument(
        "--no-liquidate",
        action="store_true",
        help="Do NOT flatten positions when the risk stop fires",
    )

    # ── Bar settings ────────────────────────────────────────────────────
    parser.add_argument(
        "--bar-size",
        default="1 hour",
        help="IBKR bar size string (e.g. '1 hour', '30 mins', '1 day')",
    )
    parser.add_argument(
        "--warmup",
        default="10 D",
        help="IBKR duration for initial warm-up history (e.g. '10 D', '4 W')",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=60,
        help="Seconds between background equity polls (0 = disabled)",
    )

    # ── Bollinger Band params ───────────────────────────────────────────
    parser.add_argument("--bb-window", type=int, default=20)
    parser.add_argument("--bb-std", type=float, default=2.0)
    parser.add_argument("--position-size", type=float, default=0.95,
                        help="Fraction of portfolio to deploy per trade")
    parser.add_argument("--stop-loss-pct", type=float, default=0.0,
                        help="Optional per-trade trailing stop (0 = disabled)")

    # ── Gamma Scalping params ───────────────────────────────────────────
    parser.add_argument("--target-dte", type=int, default=30)
    parser.add_argument("--hedge-threshold", type=float, default=0.05)
    parser.add_argument("--contracts", type=int, default=1)
    parser.add_argument("--roll-dte", type=int, default=3)
    parser.add_argument("--default-iv", type=float, default=0.20)

    # ── Misc ────────────────────────────────────────────────────────────
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log signals without placing orders",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )

    args = parser.parse_args()

    # ── Logging ─────────────────────────────────────────────────────────
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger("run_live")

    # ── Safety banner ───────────────────────────────────────────────────
    is_live_port = args.port in (7496, 4001)
    mode_label = "*** LIVE TRADING ***" if is_live_port else "PAPER TRADING"
    print(
        f"\n{'=' * 58}\n"
        f"  {mode_label}\n"
        f"  Strategy : {args.strategy}\n"
        f"  Ticker   : {args.ticker}\n"
        f"  IBKR     : {args.host}:{args.port}  clientId={args.client_id}\n"
        f"  Risk     : stop at -${args.max_loss_dollars:,.0f} "
        f"OR -{args.max_loss_pct:.1f}%\n"
        f"  Dry-run  : {'YES — no orders will be placed' if args.dry_run else 'NO'}\n"
        f"{'=' * 58}\n"
    )
    if is_live_port and not args.dry_run:
        confirm = input("  Type 'yes' to proceed with LIVE orders: ").strip().lower()
        if confirm != "yes":
            print("Aborted.")
            sys.exit(0)

    # ── Initialise DB + DataManager (needed for gamma scalping) ─────────
    from data.data_manager import DataManager
    from database.connection import init_db
    init_db()
    dm = DataManager()

    # ── Build strategy ───────────────────────────────────────────────────
    strategy = _build_strategy(args, dm)
    logger.info("Strategy ready: %s", strategy.name)

    # ── Build IBKR client ────────────────────────────────────────────────
    client = IBKRClient(
        host=args.host,
        port=args.port,
        client_id=args.client_id,
    )
    logger.info("Connecting to IBKR %s:%d …", args.host, args.port)
    client.connect()

    # ── Build risk monitor ───────────────────────────────────────────────
    risk_monitor = RiskMonitor(
        max_loss_dollars=args.max_loss_dollars,
        max_loss_pct=args.max_loss_pct,
    )

    # ── Launch ──────────────────────────────────────────────────────────
    runner = LiveRunner(
        strategy=strategy,
        client=client,
        risk_monitor=risk_monitor,
        ticker=args.ticker,
        bar_size=args.bar_size,
        warmup_duration=args.warmup,
        liquidate_on_stop=not args.no_liquidate,
        dry_run=args.dry_run,
        poll_interval_s=args.poll_interval,
    )

    try:
        runner.run()
    except SystemExit:
        pass
    except Exception as exc:
        logger.error("Unexpected error: %s", exc, exc_info=True)
        client.disconnect()
        sys.exit(1)


if __name__ == "__main__":
    main()
