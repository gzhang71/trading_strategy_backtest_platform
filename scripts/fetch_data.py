#!/usr/bin/env python3
"""
CLI utility to fetch and persist stock or option price data.

Examples
--------
# Fetch hourly stock bars for AAPL
python scripts/fetch_data.py --ticker AAPL --from 2023-01-01 --to 2023-12-31 --type stock

# Fetch daily stock bars
python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-12-31 --type stock --timespan day

# Fetch options data (requires Polygon Options Starter plan)
python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-06-30 --type options
"""
import argparse
import os
import sys

# Allow running from repo root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.data_manager import DataManager
from database.connection import init_db


def main():
    parser = argparse.ArgumentParser(description="Fetch & persist market data via Polygon")
    parser.add_argument("--ticker", required=True, help="Ticker symbol (e.g. AAPL, SPY)")
    parser.add_argument("--from", dest="from_date", required=True, help="Start date YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", required=True, help="End date YYYY-MM-DD")
    parser.add_argument(
        "--type",
        dest="data_type",
        choices=["stock", "options"],
        default="stock",
        help="Data type to fetch",
    )
    parser.add_argument(
        "--timespan",
        default="hour",
        choices=["minute", "hour", "day", "week"],
        help="Bar timespan (default: hour)",
    )
    parser.add_argument(
        "--multiplier",
        type=int,
        default=1,
        help="Timespan multiplier (default: 1)",
    )
    parser.add_argument(
        "--expiry-from",
        default=None,
        help="[options] Min expiration date YYYY-MM-DD",
    )
    parser.add_argument(
        "--expiry-to",
        default=None,
        help="[options] Max expiration date YYYY-MM-DD",
    )
    parser.add_argument(
        "--strike-range",
        type=float,
        default=0.10,
        help="[options] ATM strike ± pct range (default: 0.10 = ±10%%)",
    )
    args = parser.parse_args()

    print("Initialising database …")
    init_db()

    dm = DataManager()

    if args.data_type == "stock":
        n = dm.fetch_and_store_stock_prices(
            symbol=args.ticker,
            from_date=args.from_date,
            to_date=args.to_date,
            multiplier=args.multiplier,
            timespan=args.timespan,
        )
        print(f"Done. {n} new stock bars stored for {args.ticker}.")

    else:
        n = dm.fetch_and_store_option_prices(
            underlying=args.ticker,
            from_date=args.from_date,
            to_date=args.to_date,
            expiry_from=args.expiry_from,
            expiry_to=args.expiry_to,
            strike_pct_range=args.strike_range,
        )
        print(f"Done. {n} new option price bars stored for {args.ticker}.")


if __name__ == "__main__":
    main()
