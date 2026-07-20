import pandas as pd

from data.validation import validate_ohlcv


def test_quality_report_detects_duplicate_and_gap(daily_bars):
    duplicate = pd.concat([daily_bars, daily_bars.iloc[[0]]]).sort_index()
    report = validate_ohlcv(duplicate, expected_frequency="1D")
    assert report.duplicate_timestamps == 1
    assert not report.is_valid
