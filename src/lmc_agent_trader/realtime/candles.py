from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from ..data.indicators import REQUIRED_COLUMNS


class LiveCandleBook:
    """Maintains historical completed candles plus a tick-updated live minute."""

    def __init__(self, symbol: str, max_bars: int = 2500):
        self.symbol = symbol.upper()
        self.max_bars = max(300, int(max_bars))
        self._frame = pd.DataFrame(columns=list(REQUIRED_COLUMNS))
        self.last_sequence: int | None = None

    def seed(self, frame: pd.DataFrame) -> None:
        data = frame.loc[:, list(REQUIRED_COLUMNS)].copy()
        data["datetime"] = pd.to_datetime(data["datetime"], utc=True)
        self._frame = (
            data.sort_values("datetime")
            .drop_duplicates("datetime", keep="last")
            .tail(self.max_bars)
            .reset_index(drop=True)
        )

    def apply_chart_message(self, item: dict[str, Any]) -> None:
        timestamp_ms = _int(item.get("CHART_TIME_MILLIS") or item.get("7"))
        if timestamp_ms is None:
            return
        row = {
            "datetime": pd.to_datetime(timestamp_ms, unit="ms", utc=True),
            "open": _first_float(item, "OPEN_PRICE", "2"),
            "high": _first_float(item, "HIGH_PRICE", "3"),
            "low": _first_float(item, "LOW_PRICE", "4"),
            "close": _first_float(item, "CLOSE_PRICE", "5"),
            "volume": _first_float(item, "VOLUME", "6") or 0.0,
        }
        if any(row[key] is None for key in ("open", "high", "low", "close")):
            return
        self._upsert(row)
        seq = _first_int(item, "SEQUENCE", "1")
        if seq is not None:
            self.last_sequence = seq

    def apply_tick(self, price: float, timestamp_ms: int, total_volume: float | None = None) -> None:
        minute = pd.to_datetime(timestamp_ms, unit="ms", utc=True).floor("min")
        price = float(price)
        if self._frame.empty or self._frame.iloc[-1]["datetime"] != minute:
            volume = 0.0
            if total_volume is not None and not self._frame.empty:
                prior = float(self._frame.iloc[-1]["volume"] or 0.0)
                volume = max(0.0, float(total_volume) - prior)
            self._upsert({"datetime": minute, "open": price, "high": price, "low": price, "close": price, "volume": volume})
            return
        idx = self._frame.index[-1]
        self._frame.at[idx, "high"] = max(float(self._frame.at[idx, "high"]), price)
        self._frame.at[idx, "low"] = min(float(self._frame.at[idx, "low"]), price)
        self._frame.at[idx, "close"] = price

    def frame(self) -> pd.DataFrame:
        return self._frame.copy().tail(self.max_bars).reset_index(drop=True)

    def json_items(self, limit: int = 180) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for row in self._frame.tail(limit).itertuples(index=False):
            ts = row.datetime.to_pydatetime() if hasattr(row.datetime, "to_pydatetime") else row.datetime
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            items.append({
                "t": int(ts.timestamp() * 1000),
                "o": float(row.open), "h": float(row.high), "l": float(row.low),
                "c": float(row.close), "v": float(row.volume),
            })
        return items

    def _upsert(self, row: dict[str, Any]) -> None:
        timestamp = pd.to_datetime(row["datetime"], utc=True)
        if not self._frame.empty and bool((self._frame["datetime"] == timestamp).any()):
            idx = self._frame.index[self._frame["datetime"] == timestamp][-1]
            for key in ("open", "high", "low", "close", "volume"):
                self._frame.at[idx, key] = row[key]
        else:
            new_row = pd.DataFrame([row], columns=list(REQUIRED_COLUMNS))
            self._frame = new_row if self._frame.empty else pd.concat([self._frame, new_row], ignore_index=True)
        self._frame = self._frame.sort_values("datetime").drop_duplicates("datetime", keep="last").tail(self.max_bars).reset_index(drop=True)


def _float(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _int(value: Any) -> int | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed is None or not math.isfinite(parsed):
        return None
    return int(parsed)


def _first_float(item: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        if key in item and item[key] is not None:
            return _float(item[key])
    return None


def _first_int(item: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        if key in item and item[key] is not None:
            return _int(item[key])
    return None
