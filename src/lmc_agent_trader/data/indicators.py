from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd

from ..models import IndicatorSnapshot


REQUIRED_COLUMNS = ("datetime", "open", "high", "low", "close", "volume")


def candles_to_frame(payload: dict[str, Any]) -> pd.DataFrame:
    candles = payload.get("candles", []) if isinstance(payload, dict) else []
    frame = pd.DataFrame(candles)
    if frame.empty:
        raise ValueError("Price-history response contained no candles")
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"Price-history candles are missing columns: {missing}")

    frame = frame.loc[:, list(REQUIRED_COLUMNS)].copy()
    frame["datetime"] = pd.to_datetime(frame["datetime"], unit="ms", utc=True)
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=list(REQUIRED_COLUMNS)).sort_values("datetime")
    frame = frame.drop_duplicates(subset=["datetime"], keep="last").reset_index(drop=True)
    if frame.empty:
        raise ValueError("No valid candles remained after normalization")
    return frame


def resample_candles(frame: pd.DataFrame, interval_minutes: int) -> pd.DataFrame:
    """Aggregate normalized one-minute candles into a larger minute interval.

    Only complete chronological OHLCV bars are returned. The timestamp is the
    opening timestamp of each bucket, matching the rest of the data pipeline.
    """
    if interval_minutes <= 1:
        return frame.copy().reset_index(drop=True)
    data = frame.copy().set_index("datetime").sort_index()
    rule = f"{int(interval_minutes)}min"
    grouped = data.resample(rule, origin="start_day", label="left", closed="left")
    output = grouped.agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    # A partial live bucket can otherwise make the 2m/15m trend flip before the
    # interval has actually completed. Require the full number of one-minute
    # observations so only completed derived candles drive regime/setup logic.
    output["_source_count"] = grouped["close"].count()
    output = output.loc[output["_source_count"] >= int(interval_minutes)]
    output = output.drop(columns=["_source_count"]).dropna(subset=["open", "high", "low", "close"]).reset_index()
    return output.loc[:, list(REQUIRED_COLUMNS)]


def calculate_indicators(
    symbol: str,
    interval_minutes: int,
    frame: pd.DataFrame,
) -> IndicatorSnapshot:
    if len(frame) < 20:
        raise ValueError(f"At least 20 candles are required; received {len(frame)}")

    data = frame.copy()
    eastern_date = data["datetime"].dt.tz_convert("America/New_York").dt.date
    latest_session = eastern_date.iloc[-1]
    session = data.loc[eastern_date == latest_session].copy()
    if session.empty:
        raise ValueError("Unable to identify the latest trading session")

    typical = (session["high"] + session["low"] + session["close"]) / 3.0
    cumulative_volume = session["volume"].cumsum()
    vwap_series = (typical * session["volume"]).cumsum() / cumulative_volume.replace(0, pd.NA)

    data["ema9"] = data["close"].ewm(span=9, adjust=False).mean()
    data["ema20"] = data["close"].ewm(span=20, adjust=False).mean()
    data["ema50"] = data["close"].ewm(span=50, adjust=False).mean()
    data["ema200"] = data["close"].ewm(span=200, adjust=False).mean()
    data["sma20"] = data["close"].rolling(20, min_periods=20).mean()
    rolling_std20 = data["close"].rolling(20, min_periods=20).std(ddof=0)
    data["bb_upper"] = data["sma20"] + 2.0 * rolling_std20
    data["bb_lower"] = data["sma20"] - 2.0 * rolling_std20
    data["bb_width_pct"] = 100.0 * (data["bb_upper"] - data["bb_lower"]) / data["sma20"].replace(0, pd.NA)
    data["bb_width_percentile"] = data["bb_width_pct"].rolling(100, min_periods=20).apply(
        lambda values: float(np.mean(values <= values[-1]) * 100.0), raw=True
    )
    close_delta = data["close"].diff()
    gains = close_delta.clip(lower=0.0)
    losses = (-close_delta.clip(upper=0.0))
    average_gain = gains.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    average_loss = losses.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rs = average_gain / average_loss.replace(0, pd.NA)
    rsi14 = 100.0 - (100.0 / (1.0 + rs))
    # A one-sided run should read as 100 or 0 rather than unavailable.
    rsi14 = rsi14.where(~((average_loss == 0) & (average_gain > 0)), 100.0)
    rsi14 = rsi14.where(~((average_gain == 0) & (average_loss > 0)), 0.0)

    previous_close = data["close"].shift(1)
    true_range = pd.concat(
        [
            data["high"] - data["low"],
            (data["high"] - previous_close).abs(),
            (data["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    data["keltner_upper"] = data["ema20"] + 1.5 * atr14
    data["keltner_lower"] = data["ema20"] - 1.5 * atr14
    data["squeeze_on"] = (data["bb_upper"] < data["keltner_upper"]) & (data["bb_lower"] > data["keltner_lower"])
    data["squeeze_fired"] = data["squeeze_on"].shift(1, fill_value=False).astype(bool) & (~data["squeeze_on"])
    highest20 = data["high"].rolling(20, min_periods=20).max()
    lowest20 = data["low"].rolling(20, min_periods=20).min()
    squeeze_basis = ((highest20 + lowest20) / 2.0 + data["sma20"]) / 2.0
    data["squeeze_momentum"] = data["close"] - squeeze_basis
    data["roc10"] = 100.0 * (data["close"] / data["close"].shift(10) - 1.0)

    up_move = data["high"].diff()
    down_move = -data["low"].diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    plus_smoothed = plus_dm.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    minus_smoothed = minus_dm.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    plus_di = 100.0 * plus_smoothed / atr14.replace(0, pd.NA)
    minus_di = 100.0 * minus_smoothed / atr14.replace(0, pd.NA)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, pd.NA)
    adx14 = dx.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    previous_atr_mean = atr14.shift(1).rolling(20, min_periods=5).mean()
    atr_expansion = None
    if pd.notna(previous_atr_mean.iloc[-1]) and previous_atr_mean.iloc[-1] > 0:
        atr_expansion = float(atr14.iloc[-1] / previous_atr_mean.iloc[-1])

    previous_volume_mean = data["volume"].shift(1).rolling(20, min_periods=5).mean()
    relative_volume = None
    if pd.notna(previous_volume_mean.iloc[-1]) and previous_volume_mean.iloc[-1] > 0:
        relative_volume = float(data["volume"].iloc[-1] / previous_volume_mean.iloc[-1])

    timestamp = data["datetime"].iloc[-1].to_pydatetime()
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    return IndicatorSnapshot(
        symbol=symbol.upper(),
        interval_minutes=interval_minutes,
        timestamp=timestamp,
        close=float(data["close"].iloc[-1]),
        vwap=float(vwap_series.iloc[-1]),
        ema9=float(data["ema9"].iloc[-1]),
        ema20=float(data["ema20"].iloc[-1]),
        atr14=float(atr14.iloc[-1]),
        relative_volume=relative_volume,
        candle_count=len(data),
        adx14=None if pd.isna(adx14.iloc[-1]) else float(adx14.iloc[-1]),
        atr_expansion=atr_expansion,
        last_high=float(data["high"].iloc[-1]),
        last_low=float(data["low"].iloc[-1]),
        rsi14=None if pd.isna(rsi14.iloc[-1]) else float(rsi14.iloc[-1]),
        ema9_slope=None if len(data) < 4 else float(data["ema9"].iloc[-1] - data["ema9"].iloc[-4]),
        ema20_slope=None if len(data) < 4 else float(data["ema20"].iloc[-1] - data["ema20"].iloc[-4]),
        close_change_percent=None if len(data) < 2 or float(data["close"].iloc[-2]) == 0 else float((data["close"].iloc[-1] / data["close"].iloc[-2] - 1.0) * 100.0),
        ema50=None if pd.isna(data["ema50"].iloc[-1]) else float(data["ema50"].iloc[-1]),
        ema200=None if pd.isna(data["ema200"].iloc[-1]) else float(data["ema200"].iloc[-1]),
        sma20=None if pd.isna(data["sma20"].iloc[-1]) else float(data["sma20"].iloc[-1]),
        bollinger_upper=None if pd.isna(data["bb_upper"].iloc[-1]) else float(data["bb_upper"].iloc[-1]),
        bollinger_lower=None if pd.isna(data["bb_lower"].iloc[-1]) else float(data["bb_lower"].iloc[-1]),
        bollinger_bandwidth_percent=None if pd.isna(data["bb_width_pct"].iloc[-1]) else float(data["bb_width_pct"].iloc[-1]),
        bollinger_bandwidth_percentile=None if pd.isna(data["bb_width_percentile"].iloc[-1]) else float(data["bb_width_percentile"].iloc[-1]),
        keltner_upper=None if pd.isna(data["keltner_upper"].iloc[-1]) else float(data["keltner_upper"].iloc[-1]),
        keltner_lower=None if pd.isna(data["keltner_lower"].iloc[-1]) else float(data["keltner_lower"].iloc[-1]),
        squeeze_on=bool(data["squeeze_on"].iloc[-1]),
        squeeze_fired=bool(data["squeeze_fired"].iloc[-1]),
        squeeze_momentum=None if pd.isna(data["squeeze_momentum"].iloc[-1]) else float(data["squeeze_momentum"].iloc[-1]),
        roc10=None if pd.isna(data["roc10"].iloc[-1]) else float(data["roc10"].iloc[-1]),
    )


def calculate_market_structure(
    symbol: str,
    interval_minutes: int,
    frame: pd.DataFrame,
    *,
    as_of: datetime,
    pivot_left_bars: int = 2,
    pivot_right_bars: int = 2,
) -> "MarketStructureSnapshot":
    """Return confirmed five-minute structure without future-data leakage.

    A pivot is usable only after ``pivot_right_bars`` additional candles have
    fully closed. A higher low must be above the preceding confirmed swing low;
    a lower high must be below the preceding confirmed swing high.
    """
    from datetime import timedelta

    from ..models import MarketStructureSnapshot

    current = as_of.replace(tzinfo=timezone.utc) if as_of.tzinfo is None else as_of.astimezone(timezone.utc)
    data = frame.copy().sort_values("datetime").reset_index(drop=True)
    completed_cutoff = current - timedelta(minutes=interval_minutes)
    completed = data.loc[data["datetime"] <= completed_cutoff].copy()
    if completed.empty:
        return MarketStructureSnapshot(
            symbol=symbol.upper(),
            interval_minutes=interval_minutes,
            as_of=current,
            latest_completed_candle_at=None,
            latest_completed_close=None,
        )

    eastern_date = completed["datetime"].dt.tz_convert("America/New_York").dt.date
    latest_session = eastern_date.iloc[-1]
    session = completed.loc[eastern_date == latest_session].reset_index(drop=True)
    latest_at = session["datetime"].iloc[-1].to_pydatetime()
    latest_close = float(session["close"].iloc[-1])

    swing_lows: list[tuple[datetime, float]] = []
    swing_highs: list[tuple[datetime, float]] = []
    start = max(pivot_left_bars, 0)
    end = len(session) - max(pivot_right_bars, 0)
    for index in range(start, end):
        low = float(session.at[index, "low"])
        high = float(session.at[index, "high"])
        left_lows = [float(value) for value in session.loc[index - pivot_left_bars:index - 1, "low"]]
        right_lows = [float(value) for value in session.loc[index + 1:index + pivot_right_bars, "low"]]
        left_highs = [float(value) for value in session.loc[index - pivot_left_bars:index - 1, "high"]]
        right_highs = [float(value) for value in session.loc[index + 1:index + pivot_right_bars, "high"]]
        timestamp = session.at[index, "datetime"].to_pydatetime()
        if left_lows and right_lows and all(low < value for value in [*left_lows, *right_lows]):
            swing_lows.append((timestamp, low))
        if left_highs and right_highs and all(high > value for value in [*left_highs, *right_highs]):
            swing_highs.append((timestamp, high))

    higher_lows = [
        current_swing
        for previous_swing, current_swing in zip(swing_lows, swing_lows[1:])
        if current_swing[1] > previous_swing[1]
    ]
    lower_highs = [
        current_swing
        for previous_swing, current_swing in zip(swing_highs, swing_highs[1:])
        if current_swing[1] < previous_swing[1]
    ]
    latest_higher_low = higher_lows[-1] if higher_lows else None
    latest_lower_high = lower_highs[-1] if lower_highs else None

    return MarketStructureSnapshot(
        symbol=symbol.upper(),
        interval_minutes=interval_minutes,
        as_of=current,
        latest_completed_candle_at=latest_at,
        latest_completed_close=latest_close,
        latest_higher_low=None if latest_higher_low is None else latest_higher_low[1],
        latest_higher_low_at=None if latest_higher_low is None else latest_higher_low[0],
        latest_lower_high=None if latest_lower_high is None else latest_lower_high[1],
        latest_lower_high_at=None if latest_lower_high is None else latest_lower_high[0],
        confirmed_swing_lows=len(swing_lows),
        confirmed_swing_highs=len(swing_highs),
    )
