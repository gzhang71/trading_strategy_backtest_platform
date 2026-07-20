import pandas as pd

from backtest.portfolio import Portfolio
from backtest.strategy import Signal
from metrics.calculator import MetricsCalculator


def test_short_closing_trade_is_counted():
    portfolio = Portfolio(10_000, commission_rate=0)
    portfolio.execute_signal(Signal(None, "T", "SELL", 10), 100)
    portfolio.execute_signal(Signal(None, "T", "BUY", 10), 90)
    equity = pd.Series(
        [10_000, 10_100],
        index=pd.date_range("2025-01-01", periods=2),
    )
    result = MetricsCalculator.compute(equity, portfolio.trades, 10_000, 252)
    assert result.total_trades == 1
    assert result.total_pnl == 100
    assert result.winning_trades == 1


def test_benchmark_alignment():
    index = pd.date_range("2025-01-01", periods=5)
    equity = pd.Series([100, 101, 103, 102, 105], index=index)
    benchmark = pd.Series([100, 100, 101, 101, 102], index=index)
    result = MetricsCalculator.compute(equity, [], 100).with_benchmark(
        benchmark
    )
    assert result.benchmark_return_pct == 2
    assert result.beta is not None
