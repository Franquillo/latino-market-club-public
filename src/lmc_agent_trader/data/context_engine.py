from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Mapping

import pandas as pd

from ..market_clock import as_eastern
from ..models import (
    IndicatorSnapshot,
    MarketContextV2,
    MarketLevelSnapshot,
    PriceLevel,
    TimeframeContextSnapshot,
)
from .indicators import calculate_indicators


TIMEFRAME_ORDER = ("MONTHLY", "WEEKLY", "DAILY", "4H", "1H", "30M", "15M", "5M", "2M", "1M")


def resample_calendar_candles(frame: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resample daily candles into completed calendar weekly/monthly bars."""
    data = frame.copy().set_index("datetime").sort_index()
    output = data.resample(rule, label="right", closed="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    output = output.dropna(subset=["open", "high", "low", "close"]).reset_index()
    return output.loc[:, ["datetime", "open", "high", "low", "close", "volume"]]


def resample_regular_session(frame: pd.DataFrame, interval_minutes: int) -> pd.DataFrame:
    """Aggregate regular-session candles with buckets anchored to 9:30 ET."""
    if interval_minutes <= 30:
        return frame.copy().reset_index(drop=True)
    data = frame.copy().sort_values("datetime")
    eastern = data["datetime"].dt.tz_convert("America/New_York")
    minutes = eastern.dt.hour * 60 + eastern.dt.minute
    regular = data.loc[(minutes >= 570) & (minutes < 960)].copy()
    eastern = regular["datetime"].dt.tz_convert("America/New_York")
    regular["session_date"] = eastern.dt.date
    regular["minutes_from_open"] = (eastern.dt.hour * 60 + eastern.dt.minute) - 570
    regular["bucket"] = (regular["minutes_from_open"] // interval_minutes).astype(int)
    grouped = regular.groupby(["session_date", "bucket"], sort=True)
    output = grouped.agg(
        datetime=("datetime", "first"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        source_count=("close", "count"),
    ).reset_index(drop=True)
    # Historical bars may include a shortened final bucket. That is legitimate
    # session information, but a single-source live bucket is too noisy.
    minimum_sources = max(2, int(interval_minutes / 30 * 0.50))
    output = output.loc[output["source_count"] >= minimum_sources].drop(columns=["source_count"])
    return output.loc[:, ["datetime", "open", "high", "low", "close", "volume"]]


def build_market_context_v2(
    *,
    symbol: str,
    as_of: datetime,
    price: float,
    atr_reference: float,
    frames: Mapping[str, pd.DataFrame],
    indicators: Mapping[str, IndicatorSnapshot],
    regular_1m_frame: pd.DataFrame,
    extended_1m_frame: pd.DataFrame | None,
    daily_frame: pd.DataFrame,
) -> MarketContextV2:
    contexts: list[TimeframeContextSnapshot] = []
    compression: list[str] = []
    expansion: list[str] = []
    fired: list[str] = []

    for timeframe in TIMEFRAME_ORDER:
        indicator = indicators.get(timeframe)
        frame = frames.get(timeframe)
        if indicator is None or frame is None or frame.empty:
            continue
        structure = classify_price_structure(frame)
        context = assess_timeframe(timeframe, indicator, structure)
        contexts.append(context)
        if indicator.squeeze_on or (indicator.bollinger_bandwidth_percentile is not None and indicator.bollinger_bandwidth_percentile <= 20):
            compression.append(timeframe)
        if indicator.squeeze_fired:
            fired.append(timeframe)
        if indicator.squeeze_fired or (
            indicator.bollinger_bandwidth_percentile is not None
            and indicator.bollinger_bandwidth_percentile >= 70
            and (indicator.atr_expansion or 0.0) >= 1.0
        ):
            expansion.append(timeframe)

    by_name = {item.timeframe: item for item in contexts}
    higher_score = _weighted_group(by_name, {"MONTHLY": 0.10, "WEEKLY": 0.20, "DAILY": 0.30, "4H": 0.40})
    session_score = _weighted_group(by_name, {"1H": 0.35, "30M": 0.35, "15M": 0.30})
    execution_score = _weighted_group(by_name, {"5M": 0.50, "2M": 0.30, "1M": 0.20})
    overall = 0.25 * higher_score + 0.35 * session_score + 0.40 * execution_score
    direction = _direction(overall)
    alignment, trade_style = _alignment(higher_score, session_score, execution_score, compression)
    levels = calculate_market_levels(
        as_of=as_of,
        price=price,
        atr_reference=max(atr_reference, 0.01),
        regular_1m_frame=regular_1m_frame,
        extended_1m_frame=extended_1m_frame,
        daily_frame=daily_frame,
        indicators=indicators,
    )
    reasons = (
        f"Higher-timeframe score {higher_score:+.0f}",
        f"Session score {session_score:+.0f}",
        f"Execution score {execution_score:+.0f}",
        f"Alignment {alignment}",
        f"Nearest support {levels.nearest_support.name if levels.nearest_support else 'unavailable'}",
        f"Nearest resistance {levels.nearest_resistance.name if levels.nearest_resistance else 'unavailable'}",
    )
    return MarketContextV2(
        as_of=_utc(as_of),
        overall_direction=direction,
        overall_score=round(overall, 1),
        higher_timeframe_score=round(higher_score, 1),
        session_score=round(session_score, 1),
        execution_score=round(execution_score, 1),
        alignment_label=alignment,
        timeframes=tuple(contexts),
        levels=levels,
        compression_timeframes=tuple(compression),
        expansion_timeframes=tuple(expansion),
        squeeze_fired_timeframes=tuple(fired),
        trade_style=trade_style,
        reasons=reasons,
    )


def assess_timeframe(timeframe: str, indicator: IndicatorSnapshot, structure: str) -> TimeframeContextSnapshot:
    score = 0.0
    reasons: list[str] = []
    close = indicator.close
    if close > indicator.ema9:
        score += 8
    else:
        score -= 8
    if indicator.ema9 > indicator.ema20:
        score += 14
        reasons.append("EMA9 above EMA20")
    else:
        score -= 14
        reasons.append("EMA9 below EMA20")
    if indicator.ema50 is not None:
        score += 12 if indicator.ema20 > indicator.ema50 else -12
    if indicator.ema200 is not None and indicator.ema50 is not None:
        score += 10 if indicator.ema50 > indicator.ema200 else -10
    if (indicator.ema9_slope or 0.0) > 0:
        score += 7
    elif (indicator.ema9_slope or 0.0) < 0:
        score -= 7
    if (indicator.ema20_slope or 0.0) > 0:
        score += 6
    elif (indicator.ema20_slope or 0.0) < 0:
        score -= 6
    if indicator.rsi14 is not None:
        if indicator.rsi14 >= 60:
            score += 10
        elif indicator.rsi14 <= 40:
            score -= 10
        elif indicator.rsi14 >= 53:
            score += 4
        elif indicator.rsi14 <= 47:
            score -= 4
    if indicator.roc10 is not None:
        score += 8 if indicator.roc10 > 0 else -8 if indicator.roc10 < 0 else 0
    if structure == "HH_HL":
        score += 15
        reasons.append("higher highs / higher lows")
    elif structure == "LH_LL":
        score -= 15
        reasons.append("lower highs / lower lows")
    elif structure == "BULLISH_TRANSITION":
        score += 6
        reasons.append("bullish structure transition")
    elif structure == "BEARISH_TRANSITION":
        score -= 6
        reasons.append("bearish structure transition")
    if indicator.squeeze_fired:
        momentum = indicator.squeeze_momentum or 0.0
        score += 10 if momentum > 0 else -10 if momentum < 0 else 0
        reasons.append("squeeze fired")
    score = max(-100.0, min(100.0, score))
    trend = _direction(score)
    ema_alignment = _ema_alignment(indicator)
    if indicator.squeeze_fired:
        squeeze_state = "FIRED_UP" if (indicator.squeeze_momentum or 0.0) > 0 else "FIRED_DOWN"
    elif indicator.squeeze_on:
        squeeze_state = "ON"
    else:
        squeeze_state = "OFF"
    if indicator.bollinger_bandwidth_percentile is not None:
        reasons.append(f"BB width percentile {indicator.bollinger_bandwidth_percentile:.0f}")
    return TimeframeContextSnapshot(
        timeframe=timeframe,
        close=close,
        trend=trend,
        structure=structure,
        score=round(score, 1),
        ema_alignment=ema_alignment,
        rsi14=indicator.rsi14,
        adx14=indicator.adx14,
        bollinger_bandwidth_percentile=indicator.bollinger_bandwidth_percentile,
        sma20=indicator.sma20,
        bollinger_upper=indicator.bollinger_upper,
        bollinger_lower=indicator.bollinger_lower,
        atr14=indicator.atr14,
        relative_volume=indicator.relative_volume,
        last_high=indicator.last_high,
        last_low=indicator.last_low,
        squeeze_state=squeeze_state,
        momentum=indicator.squeeze_momentum,
        reasons=tuple(reasons),
    )


def classify_price_structure(frame: pd.DataFrame, left: int = 2, right: int = 2) -> str:
    data = frame.tail(120).reset_index(drop=True)
    if len(data) < left + right + 8:
        return "UNDETERMINED"
    highs: list[float] = []
    lows: list[float] = []
    for index in range(left, len(data) - right):
        high = float(data.at[index, "high"])
        low = float(data.at[index, "low"])
        if high > max(float(value) for value in data.loc[index-left:index-1, "high"]) and high > max(float(value) for value in data.loc[index+1:index+right, "high"]):
            highs.append(high)
        if low < min(float(value) for value in data.loc[index-left:index-1, "low"]) and low < min(float(value) for value in data.loc[index+1:index+right, "low"]):
            lows.append(low)
    high_state = None if len(highs) < 2 else "HIGHER" if highs[-1] > highs[-2] else "LOWER"
    low_state = None if len(lows) < 2 else "HIGHER" if lows[-1] > lows[-2] else "LOWER"
    if high_state == "HIGHER" and low_state == "HIGHER":
        return "HH_HL"
    if high_state == "LOWER" and low_state == "LOWER":
        return "LH_LL"
    if high_state == "HIGHER" or low_state == "HIGHER":
        return "BULLISH_TRANSITION"
    if high_state == "LOWER" or low_state == "LOWER":
        return "BEARISH_TRANSITION"
    return "RANGE"


def calculate_market_levels(
    *,
    as_of: datetime,
    price: float,
    atr_reference: float,
    regular_1m_frame: pd.DataFrame,
    extended_1m_frame: pd.DataFrame | None,
    daily_frame: pd.DataFrame,
    indicators: Mapping[str, IndicatorSnapshot],
) -> MarketLevelSnapshot:
    current_et = as_eastern(as_of)
    current_date = current_et.date()
    daily = daily_frame.copy().sort_values("datetime")
    dates = daily["datetime"].dt.tz_convert("America/New_York").dt.date
    completed = daily.loc[dates < current_date]
    previous = completed.iloc[-1] if not completed.empty else None

    weekly = resample_calendar_candles(completed, "W-FRI") if len(completed) else pd.DataFrame()
    monthly = resample_calendar_candles(completed, "ME") if len(completed) else pd.DataFrame()
    prior_week = weekly.iloc[-1] if not weekly.empty else None
    prior_month = monthly.iloc[-1] if not monthly.empty else None

    premarket_high = premarket_low = None
    source = extended_1m_frame
    if source is not None and not source.empty:
        et = source["datetime"].dt.tz_convert("America/New_York")
        minutes = et.dt.hour * 60 + et.dt.minute
        mask = (et.dt.date == current_date) & (minutes >= 240) & (minutes < 570)
        pre = source.loc[mask]
        if not pre.empty:
            premarket_high = float(pre["high"].max())
            premarket_low = float(pre["low"].min())

    et = regular_1m_frame["datetime"].dt.tz_convert("America/New_York")
    minutes = et.dt.hour * 60 + et.dt.minute
    today = regular_1m_frame.loc[et.dt.date == current_date]
    today_minutes = minutes.loc[et.dt.date == current_date]
    or15 = today.loc[(today_minutes >= 570) & (today_minutes < 585)]
    or30 = today.loc[(today_minutes >= 570) & (today_minutes < 600)]
    session_poc, value_area_high, value_area_low = _session_volume_profile(today, atr_reference)

    raw_levels: list[tuple[str, float | None, str, str]] = [
        ("Previous day high", None if previous is None else float(previous["high"]), "PRIOR_SESSION", "DAILY"),
        ("Previous day low", None if previous is None else float(previous["low"]), "PRIOR_SESSION", "DAILY"),
        ("Previous close", None if previous is None else float(previous["close"]), "PRIOR_SESSION", "DAILY"),
        ("Previous week high", None if prior_week is None else float(prior_week["high"]), "HIGHER_TIMEFRAME", "WEEKLY"),
        ("Previous week low", None if prior_week is None else float(prior_week["low"]), "HIGHER_TIMEFRAME", "WEEKLY"),
        ("Previous month high", None if prior_month is None else float(prior_month["high"]), "HIGHER_TIMEFRAME", "MONTHLY"),
        ("Previous month low", None if prior_month is None else float(prior_month["low"]), "HIGHER_TIMEFRAME", "MONTHLY"),
        ("Premarket high", premarket_high, "PREMARKET", "INTRADAY"),
        ("Premarket low", premarket_low, "PREMARKET", "INTRADAY"),
        ("Opening range 15 high", None if or15.empty else float(or15["high"].max()), "OPENING_RANGE", "15M"),
        ("Opening range 15 low", None if or15.empty else float(or15["low"].min()), "OPENING_RANGE", "15M"),
        ("Opening range 30 high", None if or30.empty else float(or30["high"].max()), "OPENING_RANGE", "30M"),
        ("Opening range 30 low", None if or30.empty else float(or30["low"].min()), "OPENING_RANGE", "30M"),
        ("Session volume POC", session_poc, "VOLUME_PROFILE", "INTRADAY"),
        ("Session value area high", value_area_high, "VOLUME_PROFILE", "INTRADAY"),
        ("Session value area low", value_area_low, "VOLUME_PROFILE", "INTRADAY"),
    ]
    daily_indicator = indicators.get("DAILY")
    weekly_indicator = indicators.get("WEEKLY")
    if daily_indicator is not None:
        raw_levels.extend([
            ("Daily EMA20", daily_indicator.ema20, "MOVING_AVERAGE", "DAILY"),
            ("Daily EMA50", daily_indicator.ema50, "MOVING_AVERAGE", "DAILY"),
            ("Daily EMA200", daily_indicator.ema200, "MOVING_AVERAGE", "DAILY"),
        ])
    if weekly_indicator is not None:
        raw_levels.extend([
            ("Weekly EMA20", weekly_indicator.ema20, "MOVING_AVERAGE", "WEEKLY"),
            ("Weekly EMA50", weekly_indicator.ema50, "MOVING_AVERAGE", "WEEKLY"),
        ])

    levels: list[PriceLevel] = []
    seen: set[tuple[str, int]] = set()
    for name, value, category, timeframe in raw_levels:
        if value is None:
            continue
        key = (name, int(round(value * 100)))
        if key in seen:
            continue
        seen.add(key)
        role = "SUPPORT" if value <= price else "RESISTANCE"
        levels.append(PriceLevel(name, float(value), category, timeframe, round(abs(price-value)/atr_reference, 2), role))
    levels.sort(key=lambda item: abs(item.value - price))
    support = max((item for item in levels if item.value <= price), key=lambda item: item.value, default=None)
    resistance = min((item for item in levels if item.value > price), key=lambda item: item.value, default=None)
    return MarketLevelSnapshot(
        previous_day_high=None if previous is None else float(previous["high"]),
        previous_day_low=None if previous is None else float(previous["low"]),
        previous_close=None if previous is None else float(previous["close"]),
        previous_week_high=None if prior_week is None else float(prior_week["high"]),
        previous_week_low=None if prior_week is None else float(prior_week["low"]),
        previous_month_high=None if prior_month is None else float(prior_month["high"]),
        previous_month_low=None if prior_month is None else float(prior_month["low"]),
        premarket_high=premarket_high,
        premarket_low=premarket_low,
        opening_range_15_high=None if or15.empty else float(or15["high"].max()),
        opening_range_15_low=None if or15.empty else float(or15["low"].min()),
        opening_range_30_high=None if or30.empty else float(or30["high"].max()),
        opening_range_30_low=None if or30.empty else float(or30["low"].min()),
        session_volume_poc=session_poc,
        session_value_area_high=value_area_high,
        session_value_area_low=value_area_low,
        nearest_support=support,
        nearest_resistance=resistance,
        reaction_levels=tuple(levels[:16]),
    )


def _session_volume_profile(frame: pd.DataFrame, atr_reference: float) -> tuple[float | None, float | None, float | None]:
    """Approximate intraday POC/VAH/VAL from candle typical-price volume.

    Schwab candle data does not expose true exchange volume-at-price. This is a
    transparent bar-based approximation and is labeled as such in the UI.
    """
    if frame.empty or float(frame["volume"].sum()) <= 0:
        return None, None, None
    bin_size = max(0.05, round(max(atr_reference, 0.01) / 20.0, 2))
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
    bins = (typical / bin_size).round() * bin_size
    profile = frame.assign(_bin=bins).groupby("_bin")["volume"].sum().sort_values(ascending=False)
    if profile.empty:
        return None, None, None
    poc = float(profile.index[0])
    threshold = float(profile.sum()) * 0.70
    selected: list[float] = []
    cumulative = 0.0
    for level, volume in profile.items():
        selected.append(float(level))
        cumulative += float(volume)
        if cumulative >= threshold:
            break
    return poc, max(selected), min(selected)


def _weighted_group(contexts: Mapping[str, TimeframeContextSnapshot], weights: Mapping[str, float]) -> float:
    available = [(contexts[name].score, weight) for name, weight in weights.items() if name in contexts]
    total = sum(weight for _, weight in available)
    return 0.0 if total <= 0 else sum(score * weight for score, weight in available) / total


def _direction(score: float) -> str:
    if score >= 45:
        return "STRONG_BULLISH"
    if score >= 15:
        return "BULLISH"
    if score <= -45:
        return "STRONG_BEARISH"
    if score <= -15:
        return "BEARISH"
    return "NEUTRAL"


def _ema_alignment(indicator: IndicatorSnapshot) -> str:
    values = [indicator.ema9, indicator.ema20]
    if indicator.ema50 is not None:
        values.append(indicator.ema50)
    if indicator.ema200 is not None:
        values.append(indicator.ema200)
    if all(left > right for left, right in zip(values, values[1:])):
        return "BULLISH_STACK"
    if all(left < right for left, right in zip(values, values[1:])):
        return "BEARISH_STACK"
    return "MIXED_STACK"


def _alignment(higher: float, session: float, execution: float, compression: list[str]) -> tuple[str, str]:
    signs = [_sign(higher), _sign(session), _sign(execution)]
    if compression and abs(session) < 20 and abs(execution) < 20:
        return "COMPRESSION", "WAIT_FOR_EXPANSION"
    if signs[0] == signs[1] == signs[2] and signs[0] != 0:
        return "FULL_ALIGNMENT", "FULLY_ALIGNED_TREND"
    if signs[1] == signs[2] and signs[1] != 0 and signs[0] == -signs[1]:
        return "INTRADAY_COUNTERTREND", "COUNTERTREND_INTRADAY"
    if signs[1] == signs[2] and signs[1] != 0:
        return "SESSION_ALIGNMENT", "INTRADAY_TREND"
    if signs[2] != 0 and signs[1] == 0:
        return "EARLY_TRANSITION", "EARLY_SESSION_TRANSITION"
    return "MIXED", "NEUTRAL"


def _sign(value: float) -> int:
    return 1 if value >= 15 else -1 if value <= -15 else 0


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
