import pytest

from backtest.costs import PerUnitCommission
from backtest.portfolio import Portfolio
from backtest.strategy import Signal


def signal(action, quantity, ticker="TEST", multiplier=1):
    return Signal(
        timestamp=None,
        ticker=ticker,
        action=action,
        quantity=quantity,
        contract_multiplier=multiplier,
    )


def test_long_round_trip_includes_both_commissions():
    portfolio = Portfolio(1_000, commission_rate=0.01)
    portfolio.execute_signal(signal("BUY", 1), 100)
    close = portfolio.execute_signal(signal("SELL", 1), 110)
    assert portfolio.cash == pytest.approx(1007.9)
    assert close.pnl == pytest.approx(7.9)
    assert close.realized_quantity == 1


def test_short_round_trip():
    portfolio = Portfolio(1_000, commission_rate=0.01, allow_short=True)
    portfolio.execute_signal(signal("SELL", 2), 100)
    assert portfolio.positions["TEST"].quantity == -2
    close = portfolio.execute_signal(signal("BUY", 2), 90)
    assert portfolio.cash == pytest.approx(1016.2)
    assert close.pnl == pytest.approx(16.2)
    assert "TEST" not in portfolio.positions


def test_option_contract_multiplier():
    portfolio = Portfolio(10_000, commission_rate=0)
    portfolio.execute_signal(signal("BUY", 1, "OPT", 100), 2.5)
    portfolio.mark_to_market({"OPT": 3.0}, None)
    assert portfolio.cash == 9_750
    assert portfolio.equity_curve[-1]["equity"] == 10_050


def test_disallow_short_resizes_sell():
    portfolio = Portfolio(1_000, allow_short=False)
    assert portfolio.execute_signal(signal("SELL", 1), 100) is None


def test_per_unit_commission_model():
    portfolio = Portfolio(
        1_000,
        commission_model=PerUnitCommission(per_unit=0.50, minimum=1),
    )
    trade = portfolio.execute_signal(signal("BUY", 10), 10)
    assert trade.commission == 5
