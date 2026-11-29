from datetime import datetime, timedelta, timezone

from lmc_agent_trader.data.indicators import calculate_indicators, candles_to_frame


def payload(count=60):
    start = datetime(2026, 8, 4, 13, 30, tzinfo=timezone.utc)
    candles = []
    for index in range(count):
        close = 100 + index * 0.1
        candles.append(
            {
                "datetime": int((start + timedelta(minutes=index)).timestamp() * 1000),
                "open": close - 0.05,
                "high": close + 0.15,
                "low": close - 0.15,
                "close": close,
                "volume": 1000 + index * 10,
            }
        )
    return {"candles": candles}


def test_indicator_snapshot_is_calculated():
    frame = candles_to_frame(payload())
    snapshot = calculate_indicators("QQQ", 1, frame)
    assert snapshot.candle_count == 60
    assert snapshot.close > snapshot.ema9 > snapshot.ema20
    assert snapshot.vwap > 100
    assert snapshot.atr14 > 0
    assert snapshot.relative_volume is not None
