from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ExperimentConfig:
    name: str
    strategy: str
    ticker: str
    from_date: str
    to_date: str
    timespan: str = "hour"
    initial_capital: float = 100_000
    commission_rate: float = 0.001
    slippage_bps: float = 0.0
    bid_ask_spread_bps: float = 0.0
    execution_timing: str = "next_open"
    strategy_params: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_json(cls, path: str | Path) -> ExperimentConfig:
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))

    def to_dict(self) -> dict:
        return asdict(self)
