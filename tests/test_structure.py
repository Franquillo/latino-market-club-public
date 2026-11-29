from datetime import datetime, timedelta, timezone

import pandas as pd

from lmc_agent_trader.data.indicators import calculate_market_structure


def frame_from_levels(lows, highs):
    start = datetime(2026, 8, 4, 13, 30, tzinfo=timezone.utc)  # 9:30 ET
    rows = []
    for index, (low, high) in enumerate(zip(lows, highs)):
        rows.append({
            "datetime": start + timedelta(minutes=5 * index),
            "open": (low + high) / 2,
            "high": high,
            "low": low,
            "close": (low + high) / 2,
            "volume": 1000,
        })
    return pd.DataFrame(rows)


def test_structure_uses_completed_candles_and_confirms_higher_low_after_two_right_bars():
    lows = [10, 9, 8, 9, 10, 10, 9, 10, 11, 10, 9]
    highs = [11, 12, 11, 12, 11, 13, 12, 11, 12, 11, 10]
    frame = frame_from_levels(lows, highs)
    as_of = frame["datetime"].iloc[-1].to_pydatetime() + timedelta(minutes=5)
    result = calculate_market_structure("QQQ", 5, frame, as_of=as_of)
    assert result.latest_higher_low == 9.0
    assert result.latest_higher_low_at == frame["datetime"].iloc[6].to_pydatetime()
    assert result.latest_completed_close is not None


def test_structure_finds_lower_high():
    lows = [8, 7, 6, 7, 8, 7, 6, 7, 8, 7, 6]
    highs = [10, 11, 12, 11, 10, 11, 11.5, 10.5, 10, 9.5, 9]
    frame = frame_from_levels(lows, highs)
    as_of = frame["datetime"].iloc[-1].to_pydatetime() + timedelta(minutes=5)
    result = calculate_market_structure("QQQ", 5, frame, as_of=as_of)
    assert result.latest_lower_high == 11.5
