import pandas as pd
import pytest


@pytest.fixture
def daily_bars() -> pd.DataFrame:
    index = pd.date_range("2025-01-01", periods=8, freq="D", tz="UTC")
    close = [100, 102, 99, 97, 101, 104, 103, 106]
    return pd.DataFrame(
        {
            "open": [99, 101, 101, 98, 98, 102, 105, 104],
            "high": [101, 103, 102, 99, 102, 105, 106, 107],
            "low": [98, 100, 98, 96, 97, 101, 102, 103],
            "close": close,
            "volume": [1_000] * len(index),
        },
        index=index,
    )
