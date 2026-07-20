from backtest.multi_asset import (
    BaseMultiAssetStrategy,
    MultiAssetBacktestEngine,
)
from backtest.strategy import Signal


class LongShortFirstBar(BaseMultiAssetStrategy):
    def on_bars(
        self,
        timestamp,
        current_bars,
        history,
        portfolio_value,
        positions,
    ):
        if len(next(iter(history.values()))) == 1:
            return [
                Signal(timestamp, "A", "BUY", 10),
                Signal(timestamp, "B", "SELL", 5),
            ]
        return []


def test_multi_asset_engine_synchronizes_and_liquidates(daily_bars):
    second = daily_bars.copy()
    second["open"] *= 2
    second["high"] *= 2
    second["low"] *= 2
    second["close"] *= 2
    result = MultiAssetBacktestEngine(
        LongShortFirstBar(),
        initial_capital=100_000,
        commission_rate=0,
    ).run({"A": daily_bars, "B": second})
    assert len(result["trades"]) == 4
    assert result["metrics"]["total_trades"] == 2
    assert result["equity_curve"]["position_value"].iloc[-1] == 0
