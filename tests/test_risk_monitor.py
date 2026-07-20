from live.risk_monitor import RiskMonitor


def test_risk_stop_is_sticky():
    monitor = RiskMonitor(max_loss_dollars=500, max_loss_pct=2)
    monitor.initialize(100_000)
    assert not monitor.check(99_600).triggered
    stopped = monitor.check(99_499)
    assert stopped.triggered
    assert monitor.check(110_000) == stopped
