import pandas as pd
import pytest

from backtest.engine import BacktestEngine
from strategies.gamma_scalping import GammaScalpingStrategy


def _option_frame(ticker, option_type, strike, expiry, index, prices):
    return pd.DataFrame(
        {
            "option_ticker": ticker,
            "strike": strike,
            "expiration": expiry,
            "option_type": option_type,
            "close": prices,
            "iv": 0.2,
            "delta": 0.5 if option_type == "call" else -0.5,
            "gamma": 0.02,
        },
        index=index,
    )


def test_empty_option_data_uses_synthetic_pair(daily_bars):
    strategy = GammaScalpingStrategy(
        {"ticker": "TEST", "contracts": 1, "target_dte": 30}
    )
    result = BacktestEngine(
        strategy, initial_capital=100_000, commission_rate=0
    ).run(daily_bars)
    option_trades = [t for t in result["trades"] if t.asset_type == "OPTION"]
    assert len(option_trades) == 4
    assert result["equity_curve"]["equity"].iloc[1] > 90_000
    assert not result["rejected_orders"]


def test_straddle_requires_same_strike_and_expiry(daily_bars):
    index = daily_bars.index
    call = _option_frame(
        "CALL", "call", 100, index[-1].date(), index, [2] * len(index)
    )
    put = _option_frame(
        "PUT", "put", 105, index[-1].date(), index, [2] * len(index)
    )
    strategy = GammaScalpingStrategy({"call_df": call, "put_df": put})
    with pytest.raises(ValueError, match="same strike"):
        strategy.on_start(daily_bars, 100_000)


def test_option_premium_is_an_asset_not_immediate_loss(daily_bars):
    index = daily_bars.index
    expiry = (index[-1] + pd.Timedelta(days=20)).date()
    call = _option_frame("CALL", "call", 100, expiry, index, [2] * len(index))
    put = _option_frame("PUT", "put", 100, expiry, index, [3] * len(index))
    result = BacktestEngine(
        GammaScalpingStrategy(
            {"ticker": "TEST", "call_df": call, "put_df": put}
        ),
        initial_capital=100_000,
        commission_rate=0,
    ).run(daily_bars)
    assert result["equity_curve"]["equity"].iloc[1] == pytest.approx(100_000)
