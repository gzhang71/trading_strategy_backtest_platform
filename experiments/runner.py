from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable

import numpy as np
import pandas as pd

from backtest.engine import BacktestEngine
from backtest.strategy import BaseStrategy


def _combinations(grid: dict[str, Iterable]) -> list[dict]:
    keys = list(grid)
    return [
        dict(zip(keys, values, strict=True))
        for values in itertools.product(*(grid[key] for key in keys))
    ]


def parameter_sweep(
    data: pd.DataFrame,
    strategy_factory: Callable[[dict], BaseStrategy],
    parameter_grid: dict[str, Iterable],
    engine_kwargs: dict | None = None,
    objective: str = "sharpe_ratio",
) -> pd.DataFrame:
    rows = []
    for params in _combinations(parameter_grid):
        result = BacktestEngine(
            strategy_factory(params), **(engine_kwargs or {})
        ).run(data)
        rows.append({**params, **result["metrics"]})
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(
        objective, ascending=False
    ).reset_index(drop=True)


def walk_forward_optimize(
    data: pd.DataFrame,
    strategy_factory: Callable[[dict], BaseStrategy],
    parameter_grid: dict[str, Iterable],
    train_bars: int,
    test_bars: int,
    engine_kwargs: dict | None = None,
    objective: str = "sharpe_ratio",
) -> pd.DataFrame:
    if train_bars < 2 or test_bars < 2:
        raise ValueError("train_bars and test_bars must both be at least 2")
    records = []
    cursor = train_bars
    while cursor + test_bars <= len(data):
        train = data.iloc[cursor - train_bars : cursor]
        test = data.iloc[cursor : cursor + test_bars]
        sweep = parameter_sweep(
            train,
            strategy_factory,
            parameter_grid,
            engine_kwargs,
            objective,
        )
        if sweep.empty:
            break
        parameter_names = list(parameter_grid)
        best = {
            name: sweep.iloc[0][name] for name in parameter_names
        }
        out = BacktestEngine(
            strategy_factory(best), **(engine_kwargs or {})
        ).run(test)
        records.append(
            {
                "train_start": train.index[0],
                "train_end": train.index[-1],
                "test_start": test.index[0],
                "test_end": test.index[-1],
                **{f"param_{key}": value for key, value in best.items()},
                **out["metrics"],
            }
        )
        cursor += test_bars
    return pd.DataFrame(records)


def monte_carlo_equity(
    equity: pd.Series,
    simulations: int = 1_000,
    seed: int = 42,
    confidence: float = 0.95,
) -> dict:
    returns = equity.pct_change().dropna().to_numpy()
    if not len(returns):
        raise ValueError("At least two equity observations are required")
    generator = np.random.default_rng(seed)
    sampled = generator.choice(
        returns, size=(simulations, len(returns)), replace=True
    )
    paths = equity.iloc[0] * np.cumprod(1 + sampled, axis=1)
    ending = paths[:, -1]
    running_max = np.maximum.accumulate(paths, axis=1)
    max_drawdowns = np.min((paths - running_max) / running_max, axis=1) * 100
    alpha = (1 - confidence) / 2
    return {
        "simulations": simulations,
        "seed": seed,
        "confidence": confidence,
        "ending_equity": {
            "lower": float(np.quantile(ending, alpha)),
            "median": float(np.median(ending)),
            "upper": float(np.quantile(ending, 1 - alpha)),
        },
        "max_drawdown_pct": {
            "lower": float(np.quantile(max_drawdowns, alpha)),
            "median": float(np.median(max_drawdowns)),
            "upper": float(np.quantile(max_drawdowns, 1 - alpha)),
        },
    }
