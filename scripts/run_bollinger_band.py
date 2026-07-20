#!/usr/bin/env python3
"""
Bollinger Band backtest demo.

Steps
-----
1. Init DB (create tables if they don't exist)
2. Fetch + persist hourly AAPL bars via Polygon
3. Load the bars into a DataFrame
4. Run the BollingerBandStrategy backtest
5. Generate an interactive HTML report and open it in the browser

Usage
-----
python scripts/run_bollinger_band.py
python scripts/run_bollinger_band.py --ticker MSFT --from 2022-01-01 --to 2024-01-01
"""
import argparse
import os
import sys
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.engine import BacktestEngine
from data.data_manager import DataManager
from database.connection import init_db
from reporting.html_report import generate_report
from strategies.bollinger_band import BollingerBandStrategy


def main():
    parser = argparse.ArgumentParser(description="Run Bollinger Band backtest")
    parser.add_argument("--ticker", default="AAPL")
    parser.add_argument("--from", dest="from_date", default="2023-01-01")
    parser.add_argument("--to", dest="to_date", default="2024-01-01")
    parser.add_argument("--timespan", default="hour", choices=["minute", "hour", "day"])
    parser.add_argument("--window", type=int, default=20, help="BB window (default 20)")
    parser.add_argument("--std", type=float, default=2.0, help="Band width std devs (default 2.0)")
    parser.add_argument("--capital", type=float, default=100_000)
    parser.add_argument("--commission", type=float, default=0.001)
    parser.add_argument("--slippage-bps", type=float, default=0.0)
    parser.add_argument("--spread-bps", type=float, default=0.0)
    parser.add_argument("--benchmark", default="SPY", help="Benchmark ticker (default: SPY, use 'none' to disable)")
    parser.add_argument("--no-fetch", action="store_true", help="Skip Polygon fetch, use DB only")
    parser.add_argument("--no-open", action="store_true", help="Don't open the report in browser")
    args = parser.parse_args()

    print("=" * 60)
    print(f"  Bollinger Band Backtest  |  {args.ticker}  |  {args.from_date} → {args.to_date}")
    print("=" * 60)

    # 1. Database
    print("\n[1/5] Initialising database …")
    init_db()

    dm = DataManager()

    # 2. Fetch data
    if not args.no_fetch:
        print(f"\n[2/5] Fetching {args.timespan} bars for {args.ticker} …")
        dm.fetch_and_store_stock_prices(
            symbol=args.ticker,
            from_date=args.from_date,
            to_date=args.to_date,
            timespan=args.timespan,
        )
    else:
        print("\n[2/5] Skipping fetch (--no-fetch).")

    # 3. Load data
    print("\n[3/5] Loading price data from DB …")
    price_df = dm.get_stock_prices(
        symbol=args.ticker,
        from_date=args.from_date,
        to_date=args.to_date,
        timespan=args.timespan,
    )

    if price_df.empty:
        print("ERROR: No price data found. Run without --no-fetch or check your DB credentials.")
        sys.exit(1)

    print(f"      Loaded {len(price_df)} bars  "
          f"({price_df.index[0].strftime('%Y-%m-%d')} → {price_df.index[-1].strftime('%Y-%m-%d')})")

    # 4. Backtest
    print("\n[4/5] Running backtest …")
    strategy = BollingerBandStrategy(
        params={
            "ticker": args.ticker,
            "window": args.window,
            "num_std": args.std,
            "position_size_pct": 0.95,
        }
    )
    engine = BacktestEngine(
        strategy=strategy,
        initial_capital=args.capital,
        commission_rate=args.commission,
        slippage_bps=args.slippage_bps,
        bid_ask_spread_bps=args.spread_bps,
    )
    result = engine.run(price_df)

    m = result["metrics"]
    print(f"\n  Total return : {m['total_return_pct']:>8.2f}%")
    print(f"  Annual return: {m['annual_return_pct']:>8.2f}%")
    print(f"  Sharpe       : {m['sharpe_ratio']:>8.3f}")
    print(f"  Max drawdown : {m['max_drawdown_pct']:>8.2f}%")
    print(f"  Win rate     : {m['win_rate_pct']:>8.1f}%")
    print(f"  Trades       : {m['total_trades']:>8d}")

    # 5. Report
    print("\n[5/5] Generating HTML report …")
    band_df = strategy.get_band_df()
    overlays = {}
    if not band_df.empty:
        overlays = {
            "BB Upper": band_df["upper"],
            "BB SMA": band_df["sma"],
            "BB Lower": band_df["lower"],
        }

    # Load benchmark (default SPY); skip if ticker IS the benchmark or disabled
    benchmark_label = args.benchmark.upper()
    benchmark_prices = None
    if benchmark_label != "NONE" and benchmark_label != args.ticker.upper():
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

    output_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "reports",
        f"bollinger_band_{args.ticker}_{args.from_date}_{args.to_date}.html",
    )
    report_path = generate_report(
        result=result,
        strategy_name="Bollinger Band",
        ticker=args.ticker,
        output_path=output_path,
        extra_overlays=overlays,
        benchmark_prices=benchmark_prices,
        benchmark_label=benchmark_label,
    )

    if not args.no_open:
        webbrowser.open(f"file://{report_path}")


if __name__ == "__main__":
    main()
