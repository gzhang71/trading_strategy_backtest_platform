from experiments.runner import (
    monte_carlo_equity,
    parameter_sweep,
    walk_forward_optimize,
)
from experiments.store import ExperimentStore
from strategies.bollinger_band import BollingerBandStrategy


def factory(params):
    return BollingerBandStrategy(
        {"ticker": "TEST", "position_size_pct": 0.5, **params}
    )


def test_parameter_sweep_and_walk_forward(daily_bars):
    grid = {"window": [2, 3], "num_std": [1.0]}
    sweep = parameter_sweep(
        daily_bars,
        factory,
        grid,
        {"initial_capital": 10_000, "commission_rate": 0},
    )
    assert len(sweep) == 2
    walked = walk_forward_optimize(
        daily_bars,
        factory,
        grid,
        train_bars=4,
        test_bars=2,
        engine_kwargs={"initial_capital": 10_000, "commission_rate": 0},
    )
    assert len(walked) == 2


def test_monte_carlo_is_deterministic(daily_bars):
    result = monte_carlo_equity(daily_bars["close"], simulations=100, seed=7)
    repeated = monte_carlo_equity(daily_bars["close"], simulations=100, seed=7)
    assert result == repeated


def test_experiment_store(tmp_path):
    store = ExperimentStore(tmp_path / "runs.db")
    run_id = store.save("test", {"a": 1}, {"sharpe_ratio": 2})
    runs = store.list_runs()
    assert runs[0]["id"] == run_id
    assert runs[0]["metrics"]["sharpe_ratio"] == 2
