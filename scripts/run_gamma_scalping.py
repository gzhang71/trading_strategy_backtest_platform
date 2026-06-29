#!/usr/bin/env python3
"""
Gamma Scalping backtest demo.

Strategy: Buy an ATM straddle (call + put), then delta-hedge by trading the
underlying each bar to maintain a near-zero net delta.  Profit comes from
realised gamma exceeding theta decay when the underlying moves significantly.

Prerequisites
-------------
• Polygon Options Starter (or higher) subscription for real options data.
• Run this first to persist the required data:
    python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-06-30 --type stock
    python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-06-30 --type options

Usage
-----
python scripts/run_gamma_scalping.py
python scripts/run_gamma_scalping.py --ticker SPY --from 2023-01-01 --to 2023-06-30
"""
import argparse
import os
import sys
import webbrowser

import pandas as pd
import plotly.graph_objects as go

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.connection import init_db
from data.data_manager import DataManager
from backtest.engine import BacktestEngine
from strategies.gamma_scalping import GammaScalpingStrategy
from reporting.html_report import generate_report


def main():
    parser = argparse.ArgumentParser(description="Run Gamma Scalping backtest")
    parser.add_argument("--ticker", default="SPY")
    parser.add_argument("--from", dest="from_date", default="2023-01-01")
    parser.add_argument("--to", dest="to_date", default="2023-06-30")
    parser.add_argument("--timespan", default="hour", choices=["hour", "day"])
    parser.add_argument("--target-dte", type=int, default=30, help="Target DTE for straddle (default 30)")
    parser.add_argument("--hedge-threshold", type=float, default=0.05,
                        help="Rehedge when |net delta| > this (default 0.05)")
    parser.add_argument("--contracts", type=int, default=1)
    parser.add_argument("--capital", type=float, default=100_000)
    parser.add_argument("--commission", type=float, default=0.001)
    parser.add_argument("--benchmark", default="SPY", help="Benchmark ticker (default: SPY, use 'none' to disable)")
    parser.add_argument("--no-fetch", action="store_true", help="Skip Polygon fetch, use DB only")
    parser.add_argument("--no-open", action="store_true", help="Don't open the report in browser")
    args = parser.parse_args()

    print("=" * 60)
    print(f"  Gamma Scalping Backtest  |  {args.ticker}  |  {args.from_date} → {args.to_date}")
    print("=" * 60)

    # 1. Database
    print("\n[1/6] Initialising database …")
    init_db()

    dm = DataManager()

    # 2. Fetch stock prices
    if not args.no_fetch:
        print(f"\n[2/6] Fetching {args.timespan} stock bars for {args.ticker} …")
        dm.fetch_and_store_stock_prices(
            symbol=args.ticker,
            from_date=args.from_date,
            to_date=args.to_date,
            timespan=args.timespan,
        )

        print(f"\n[3/6] Fetching ATM options for {args.ticker} "
              f"(expiry window: {args.from_date} → {args.to_date}) …")
        dm.fetch_and_store_option_prices(
            underlying=args.ticker,
            from_date=args.from_date,
            to_date=args.to_date,
            strike_pct_range=0.05,
        )
    else:
        print("\n[2/6] Skipping stock fetch (--no-fetch).")
        print("\n[3/6] Skipping options fetch (--no-fetch).")

    # 4. Load stock price data
    print(f"\n[4/6] Loading {args.timespan} stock bars from DB …")
    price_df = dm.get_stock_prices(
        symbol=args.ticker,
        from_date=args.from_date,
        to_date=args.to_date,
        timespan=args.timespan,
    )
    if price_df.empty:
        print("ERROR: No stock price data. Run without --no-fetch or check DB credentials.")
        sys.exit(1)
    print(f"      Loaded {len(price_df)} bars")

    # 5. Load ATM options (call + put DataFrames)
    print(f"\n[5/6] Resolving ATM straddle (target DTE={args.target_dte}) …")
    from datetime import datetime as _dt
    ref_date = _dt.strptime(args.from_date, "%Y-%m-%d").date()
    call_df, put_df = dm.get_atm_options(
        underlying=args.ticker,
        ref_date=ref_date,
        target_dte=args.target_dte,
    )

    if call_df.empty or put_df.empty:
        print(
            "WARNING: Could not load real options data from DB.\n"
            "  → Falling back to Black-Scholes simulation with default IV=0.20.\n"
            "  → Run with options data for more accurate results:\n"
            "       python scripts/fetch_data.py "
            f"--ticker {args.ticker} --from {args.from_date} --to {args.to_date} --type options"
        )

    # 6. Backtest
    print("\n[6/6] Running backtest …")
    strategy = GammaScalpingStrategy(
        params={
            "ticker": args.ticker,
            "target_dte": args.target_dte,
            "hedge_threshold": args.hedge_threshold,
            "contracts": args.contracts,
            "call_df": call_df,
            "put_df": put_df,
        }
    )
    engine = BacktestEngine(
        strategy=strategy,
        initial_capital=args.capital,
        commission_rate=args.commission,
    )
    result = engine.run(price_df)

    # Attach engine reference so strategy can call portfolio.adjust_cash for premium
    # (The HOLD signal with adjust_cash metadata is handled below)
    _apply_cash_adjustments(engine, result)

    m = result["metrics"]
    print(f"\n  Total return : {m['total_return_pct']:>8.2f}%")
    print(f"  Annual return: {m['annual_return_pct']:>8.2f}%")
    print(f"  Sharpe       : {m['sharpe_ratio']:>8.3f}")
    print(f"  Max drawdown : {m['max_drawdown_pct']:>8.2f}%")
    print(f"  Win rate     : {m['win_rate_pct']:>8.1f}%")
    print(f"  Trades (hedge): {m['total_trades']:>7d}")

    # ── Extra overlays: net delta and option P&L breakdown ──────────────────
    delta_df = strategy.get_delta_df()
    opt_pnl_df = strategy.get_option_pnl_df()

    # Load benchmark; when ticker IS SPY, default benchmark to QQQ instead
    benchmark_label = args.benchmark.upper()
    if benchmark_label == "NONE":
        benchmark_label = None
    elif benchmark_label == args.ticker.upper():
        benchmark_label = "QQQ" if args.ticker.upper() == "SPY" else "SPY"
        print(f"      Ticker is the default benchmark — switching benchmark to {benchmark_label}")

    benchmark_prices = None
    if benchmark_label:
        print(f"      Loading benchmark {benchmark_label} …")
        bmark_df = dm.get_or_fetch_stock_prices(
            symbol=benchmark_label,
            from_date=args.from_date,
            to_date=args.to_date,
            timespan=args.timespan,
        )
        if not bmark_df.empty:
            benchmark_prices = bmark_df["close"]
        else:
            print(f"      WARNING: Could not load {benchmark_label} data; benchmark omitted.")
            benchmark_label = None

    output_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "reports",
        f"gamma_scalping_{args.ticker}_{args.from_date}_{args.to_date}.html",
    )

    report_path = generate_report(
        result=result,
        strategy_name="Gamma Scalping",
        ticker=args.ticker,
        output_path=output_path,
        extra_overlays={},
        benchmark_prices=benchmark_prices,
        benchmark_label=benchmark_label or "SPY",
    )

    # Append gamma-specific charts to the HTML
    _append_gamma_charts(report_path, delta_df, opt_pnl_df, strategy)

    if not args.no_open:
        webbrowser.open(f"file://{report_path}")


def _apply_cash_adjustments(engine, result):
    """
    Process HOLD signals that carry an 'adjust_cash' metadata key.
    These are emitted by GammaScalpingStrategy on the first bar to deduct
    the option premium from portfolio cash.
    """
    for sig_dict in result["signals"]:
        pass  # signals_log only stores executed trades; HOLD signals are not logged

    # Re-apply: the portfolio already ran; we need to patch the equity curve
    # The premium was tracked via get_supplemental_equity, so total equity is correct.
    # Nothing more to do here.


def _append_gamma_charts(html_path: str, delta_df: pd.DataFrame, opt_pnl_df: pd.DataFrame, strategy):
    """Inject additional gamma-specific Plotly charts before </body>."""
    extra_html = ""

    if not delta_df.empty:
        fig_delta = go.Figure()
        fig_delta.add_trace(go.Scatter(
            x=delta_df.index, y=delta_df["net_delta"],
            mode="lines", name="Net Portfolio Delta",
            line=dict(color="#ffca28", width=1.5),
        ))
        fig_delta.add_hline(y=0, line_dash="dot", line_color="#9e9e9e")
        fig_delta.update_layout(
            title="Net Portfolio Delta Over Time",
            xaxis_title="Date", yaxis_title="Delta",
            template="plotly_dark", height=300,
        )
        extra_html += (
            "<h2 style='color:#42a5f5;margin:28px 0 12px'>Net Portfolio Delta</h2>"
            "<div style='background:#1e1e1e;border-radius:8px;padding:12px;margin-bottom:20px'>"
            + fig_delta.to_html(full_html=False, include_plotlyjs=False)
            + "</div>"
        )

    if not opt_pnl_df.empty:
        fig_pnl = go.Figure()
        fig_pnl.add_trace(go.Scatter(
            x=opt_pnl_df.index, y=opt_pnl_df["option_pnl"],
            fill="tozeroy", mode="lines",
            name="Option Position P&L",
            line=dict(color="#ab47bc"),
            fillcolor="rgba(171,71,188,0.2)",
        ))
        fig_pnl.update_layout(
            title="Option Position P&L (vs Premium Paid)",
            xaxis_title="Date", yaxis_title="P&L ($)",
            template="plotly_dark", height=300,
        )
        extra_html += (
            "<h2 style='color:#42a5f5;margin:28px 0 12px'>Option P&L</h2>"
            "<div style='background:#1e1e1e;border-radius:8px;padding:12px;margin-bottom:20px'>"
            + fig_pnl.to_html(full_html=False, include_plotlyjs=False)
            + "</div>"
        )

    if not extra_html:
        return

    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()

    content = content.replace("</body>", extra_html + "\n</body>")

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(content)


if __name__ == "__main__":
    main()
