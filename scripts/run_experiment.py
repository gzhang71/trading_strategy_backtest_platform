#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.engine import BacktestEngine
from data.data_manager import DataManager
from experiments.config import ExperimentConfig
from experiments.store import ExperimentStore
from reporting.html_report import generate_report
from strategies.bollinger_band import BollingerBandStrategy


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run and persist a JSON-configured experiment"
    )
    parser.add_argument("config", help="Path to experiment JSON")
    parser.add_argument("--store", default="experiments.db")
    args = parser.parse_args()
    config = ExperimentConfig.from_json(args.config)
    data = DataManager().get_stock_prices(
        config.ticker,
        config.from_date,
        config.to_date,
        config.timespan,
    )
    if data.empty:
        raise SystemExit("No matching data in the configured database")
    if config.strategy != "bollinger_band":
        raise SystemExit("JSON runner currently supports strategy=bollinger_band")
    strategy = BollingerBandStrategy(
        {"ticker": config.ticker, **config.strategy_params}
    )
    result = BacktestEngine(
        strategy,
        initial_capital=config.initial_capital,
        commission_rate=config.commission_rate,
        execution_timing=config.execution_timing,
        slippage_bps=config.slippage_bps,
        bid_ask_spread_bps=config.bid_ask_spread_bps,
    ).run(data)
    output = f"reports/{config.name.replace(' ', '_')}.html"
    generate_report(result, config.name, config.ticker, output)
    run_id = ExperimentStore(args.store).save(
        config.name, config.to_dict(), result["metrics"], output
    )
    print(f"Saved experiment {run_id} → {output}")


if __name__ == "__main__":
    main()
