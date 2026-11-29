from __future__ import annotations

import pandas as pd

from lmc_agent_trader.realtime.candles import LiveCandleBook


def _frame() -> pd.DataFrame:
    return pd.DataFrame({
        "datetime": pd.date_range("2026-08-06 13:30:00+00:00", periods=3, freq="min"),
        "open": [100.0, 100.5, 101.0],
        "high": [100.6, 101.0, 101.4],
        "low": [99.9, 100.4, 100.8],
        "close": [100.5, 101.0, 101.2],
        "volume": [1000, 1200, 900],
    })


def test_tick_updates_developing_minute() -> None:
    book = LiveCandleBook("QQQ")
    book.seed(_frame())
    ts = int(pd.Timestamp("2026-08-06 13:32:30+00:00").timestamp() * 1000)
    book.apply_tick(101.6, ts)
    row = book.frame().iloc[-1]
    assert row["close"] == 101.6
    assert row["high"] == 101.6
    assert row["low"] == 100.8


def test_chart_message_uses_schwab_py_labeled_fields() -> None:
    book = LiveCandleBook("QQQ")
    ts = int(pd.Timestamp("2026-08-06 13:33:00+00:00").timestamp() * 1000)
    book.apply_chart_message({
        "SYMBOL": "QQQ", "SEQUENCE": 42, "OPEN_PRICE": 101.2,
        "HIGH_PRICE": 101.8, "LOW_PRICE": 101.0, "CLOSE_PRICE": 101.7,
        "VOLUME": 1500, "CHART_TIME_MILLIS": ts,
    })
    row = book.frame().iloc[-1]
    assert row["open"] == 101.2
    assert row["close"] == 101.7
    assert book.last_sequence == 42
