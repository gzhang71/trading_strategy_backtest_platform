from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class DataQualityReport:
    rows: int
    duplicate_timestamps: int
    missing_values: int
    invalid_ohlc_rows: int
    non_monotonic: bool
    suspicious_gaps: int
    corporate_action_candidates: int

    @property
    def is_valid(self) -> bool:
        return (
            self.rows > 0
            and self.duplicate_timestamps == 0
            and self.missing_values == 0
            and self.invalid_ohlc_rows == 0
            and not self.non_monotonic
        )


def validate_ohlcv(
    data: pd.DataFrame, expected_frequency: str | None = None
) -> DataQualityReport:
    required = ["open", "high", "low", "close", "volume"]
    missing_columns = [c for c in required if c not in data]
    if missing_columns:
        raise ValueError(f"Missing OHLCV columns: {missing_columns}")
    duplicates = int(data.index.duplicated().sum())
    missing = int(data[required].isna().sum().sum())
    invalid = (
        (data["low"] > data[["open", "close", "high"]].min(axis=1))
        | (data["high"] < data[["open", "close", "low"]].max(axis=1))
        | (data["volume"] < 0)
    )
    gaps = 0
    if expected_frequency and len(data) > 1:
        expected = pd.Timedelta(expected_frequency)
        gaps = int((data.index.to_series().diff() > expected * 1.5).sum())
    return DataQualityReport(
        rows=len(data),
        duplicate_timestamps=duplicates,
        missing_values=missing,
        invalid_ohlc_rows=int(invalid.sum()),
        non_monotonic=not data.index.is_monotonic_increasing,
        suspicious_gaps=gaps,
        corporate_action_candidates=int(
            (data["close"].pct_change().abs() > 0.30).sum()
        ),
    )
