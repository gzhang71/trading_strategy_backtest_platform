from types import SimpleNamespace

from backtest.strategy import BaseStrategy, Signal
from live.live_runner import LiveRunner
from live.risk_monitor import RiskMonitor
from strategies.bollinger_band import BollingerBandStrategy


class NoopStrategy(BaseStrategy):
    def on_bar(
        self,
        timestamp,
        current_bar,
        historical_data,
        portfolio_value,
        positions,
    ):
        return []


class MockClient:
    def __init__(self):
        self.orders = []
        self.ib = SimpleNamespace(disconnect=lambda: None)

    def place_market_order(self, contract, action, quantity):
        self.orders.append((action, quantity))
        return SimpleNamespace(orderStatus=SimpleNamespace(status="Filled"))

    def wait_for_order(self, trade, timeout):
        return trade.orderStatus.status

    def get_positions(self):
        return {}

    def get_net_liquidation(self):
        return 100_000


def make_runner(strategy=None, dry_run=False):
    return LiveRunner(
        strategy or NoopStrategy(),
        MockClient(),
        RiskMonitor(500, 2),
        "TEST",
        dry_run=dry_run,
        poll_interval_s=0,
    )


def test_duplicate_live_signal_is_suppressed():
    runner = make_runner()
    runner._contract = object()
    signal = Signal(None, "TEST", "BUY", 1)
    runner._execute_signals([signal, signal])
    assert runner.client.orders == [("BUY", 1)]


def test_bollinger_reconciles_existing_broker_position():
    strategy = BollingerBandStrategy({"ticker": "TEST"})
    strategy.on_start(None, 100_000)
    strategy.reconcile_positions(
        {"TEST": SimpleNamespace(quantity=10, avg_cost=101)}
    )
    assert strategy._in_position
    assert strategy._entry_price == 101


def test_three_equity_failures_stop_order_generation():
    runner = make_runner()
    runner._running = True
    runner.client.get_net_liquidation = lambda: (_ for _ in ()).throw(
        RuntimeError("down")
    )
    runner._safe_get_equity()
    runner._safe_get_equity()
    runner._safe_get_equity()
    assert not runner._running
