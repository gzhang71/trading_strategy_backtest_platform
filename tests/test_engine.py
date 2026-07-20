import pytest

from backtest.engine import BacktestEngine
from backtest.strategy import BaseStrategy, Signal


class BuyFirstBar(BaseStrategy):
    def on_start(self, data, portfolio_value):
        self.done = False

    def on_bar(
        self,
        timestamp,
        current_bar,
        historical_data,
        portfolio_value,
        positions,
    ):
        if self.done:
            return []
        self.done = True
        return [Signal(timestamp, "TEST", "BUY", 1)]


class BuyLastBar(BaseStrategy):
    def on_bar(
        self,
        timestamp,
        current_bar,
        historical_data,
        portfolio_value,
        positions,
    ):
        if len(historical_data) == 8:
            return [Signal(timestamp, "TEST", "BUY", 1)]
        return []


def test_next_bar_open_prevents_same_close_lookahead(daily_bars):
    result = BacktestEngine(
        BuyFirstBar(), initial_capital=1_000, commission_rate=0
    ).run(daily_bars)
    assert result["trades"][0].fill_price == daily_bars.iloc[1]["open"]
    assert result["trades"][0].timestamp == daily_bars.index[1]


def test_liquidation_is_in_final_equity(daily_bars):
    engine = BacktestEngine(
        BuyFirstBar(), initial_capital=1_000, commission_rate=0.01
    )
    result = engine.run(daily_bars)
    assert result["metrics"]["final_equity"] == pytest.approx(
        engine.portfolio.cash
    )
    assert not engine.portfolio.positions


def test_last_bar_signal_is_rejected(daily_bars):
    result = BacktestEngine(BuyLastBar()).run(daily_bars)
    assert not result["trades"]
    assert result["rejected_orders"][0].reason == "end_of_data_before_next_bar"


def test_same_close_is_explicit_compatibility_mode(daily_bars):
    result = BacktestEngine(
        BuyFirstBar(), commission_rate=0, execution_timing="same_close"
    ).run(daily_bars)
    assert result["trades"][0].fill_price == daily_bars.iloc[0]["close"]


def test_invalid_ohlc_rejected(daily_bars):
    daily_bars.loc[daily_bars.index[0], "low"] = 200
    with pytest.raises(ValueError, match="invalid OHLC"):
        BacktestEngine(BuyFirstBar()).run(daily_bars)
