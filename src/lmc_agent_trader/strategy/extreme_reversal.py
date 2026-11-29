from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..models import LiveMarketSnapshot, TimeframeContextSnapshot


@dataclass(frozen=True)
class ExtremeBullishReversalAssessment:
    phase: str
    score: float
    active: bool
    authorized: bool
    reasons: tuple[str, ...]
    metrics: dict[str, Any]

    def to_state(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "score": round(self.score, 1),
            "active": bool(self.active),
            "authorized": bool(self.authorized),
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
        }


def assess_extreme_bullish_reversal(
    snapshot: LiveMarketSnapshot,
    config: dict[str, Any] | None = None,
) -> ExtremeBullishReversalAssessment:
    """Detect a capitulation low, then require price confirmation before CALL authority.

    This module is deliberately one-sided. Historical QQQ testing supported
    bullish capitulation reversals, while symmetric 1h overbought->PUT fading
    performed poorly. An extreme reading only ARMS the setup; it never buys a
    falling knife. Fast EMA/RSI recovery plus a material rebound are required
    before the normal bearish session-context gate may be overridden.
    """
    cfg = config or {}
    if not bool(cfg.get("extreme_bullish_reversal_enabled", True)):
        return ExtremeBullishReversalAssessment("DISABLED", 0.0, False, False, ("Extreme bullish reversal disabled",), {})

    q1 = snapshot.qqq_1m
    q2 = snapshot.qqq_2m or q1
    q5 = snapshot.qqq_5m
    q15 = snapshot.qqq_15m or q5
    price = float(snapshot.qqq_quote.price)
    atr = max(float(q5.atr14 or q1.atr14 or 0.01), 0.01)

    rsi_limit = float(cfg.get("extreme_reversal_15m_rsi_max", 30.0))
    close_z_limit = float(cfg.get("extreme_reversal_15m_close_z_max", -3.0))
    wick_z_limit = float(cfg.get("extreme_reversal_15m_wick_z_max", -3.5))
    min_rvol = float(cfg.get("extreme_reversal_15m_rvol_min", 1.5))
    one_hour_rsi_limit = float(cfg.get("extreme_reversal_1h_rsi_max", 40.0))
    rebound_needed = float(cfg.get("extreme_reversal_min_rebound_atr", 0.50))
    min_score = float(cfg.get("extreme_reversal_authority_score", 85.0))

    close_z = _bollinger_z(q15.close, q15.sma20, q15.bollinger_lower)
    wick_value = q15.last_low if q15.last_low is not None else q15.close
    wick_z = _bollinger_z(wick_value, q15.sma20, q15.bollinger_lower)
    rsi15 = q15.rsi14
    rvol15 = q15.relative_volume

    rsi_extreme = rsi15 is not None and rsi15 <= rsi_limit
    band_extreme = (close_z is not None and close_z <= close_z_limit) or (wick_z is not None and wick_z <= wick_z_limit)
    volume_climax = rvol15 is not None and rvol15 >= min_rvol

    one_hour = _timeframe(snapshot, "1H")
    hour_band_breach = False
    hour_rsi_support = False
    if one_hour is not None:
        hour_low = one_hour.last_low if one_hour.last_low is not None else one_hour.close
        hour_band_breach = one_hour.bollinger_lower is not None and hour_low <= one_hour.bollinger_lower
        hour_rsi_support = one_hour.rsi14 is not None and one_hour.rsi14 <= one_hour_rsi_limit
    hour_capitulation = hour_band_breach and (hour_rsi_support or (one_hour is not None and one_hour.score <= -30.0))

    # Live context normally carries 1h data. If it is temporarily unavailable,
    # require an even stronger 15m volume/ATR shock instead of failing open.
    fallback_capitulation = (
        one_hour is None
        and volume_climax
        and rvol15 is not None and rvol15 >= max(min_rvol, 1.8)
        and (q15.atr_expansion or 0.0) >= 1.20
    )
    capitulation = rsi_extreme and band_extreme and volume_climax and (hour_capitulation or fallback_capitulation)

    low = float(wick_value)
    rebound_atr = max(0.0, (price - low) / atr)
    ema20_reclaim = price > q1.ema20 and q1.close > q1.ema20
    ema9_reclaim = price > q1.ema9 and (q1.ema9_slope is None or q1.ema9_slope > 0)
    q2_reclaim = q2.close > q2.ema9 and (q2.ema9_slope is None or q2.ema9_slope > 0 or q2.ema9 > q2.ema20)
    no_new_low = (q1.last_low is None) or float(q1.last_low) >= low - atr * 0.05
    rsi_recovery = (q1.rsi14 is None or q1.rsi14 >= 35.0) and (q2.rsi14 is None or q2.rsi14 >= 30.0)
    vwap_reclaim = price > q1.vwap

    points = 0.0
    points += 20.0 if rsi_extreme else 0.0
    points += 20.0 if band_extreme else 0.0
    points += 12.0 if volume_climax else 0.0
    points += 13.0 if (hour_capitulation or fallback_capitulation) else 0.0
    points += 10.0 if ema20_reclaim else 0.0
    points += 7.0 if ema9_reclaim else 0.0
    points += 7.0 if q2_reclaim else 0.0
    points += 6.0 if rebound_atr >= rebound_needed else 0.0
    points += 3.0 if rsi_recovery else 0.0
    points += 2.0 if vwap_reclaim else 0.0
    score = min(100.0, points)

    confirmed = (
        capitulation
        and ema20_reclaim
        and ema9_reclaim
        and q2_reclaim
        and rebound_atr >= rebound_needed
        and no_new_low
        and rsi_recovery
    )
    authorized = confirmed and score >= min_score

    if authorized:
        phase = "CONFIRMED"
    elif capitulation and (ema20_reclaim or ema9_reclaim or q2_reclaim):
        phase = "REVERSAL_ARMED"
    elif capitulation:
        phase = "CAPITULATION"
    elif rsi_extreme and band_extreme:
        phase = "EXTREME_WATCH"
    else:
        phase = "INACTIVE"

    reasons: list[str] = []
    if rsi_extreme:
        reasons.append(f"15m RSI {rsi15:.1f} <= {rsi_limit:.1f}")
    if band_extreme:
        reasons.append(f"15m Bollinger excursion close {close_z if close_z is not None else float('nan'):.2f}σ / wick {wick_z if wick_z is not None else float('nan'):.2f}σ")
    if volume_climax:
        reasons.append(f"15m RVOL {rvol15:.2f}x")
    if hour_capitulation:
        reasons.append("1h lower-Bollinger breach confirms larger-timeframe capitulation")
    elif fallback_capitulation:
        reasons.append("1h unavailable; stronger 15m volume/ATR fallback passed")
    if capitulation:
        reasons.append(f"rebound {rebound_atr:.2f} ATR from capitulation low ${low:.2f}")
    if ema20_reclaim:
        reasons.append("1m EMA20 reclaimed")
    if ema9_reclaim:
        reasons.append("1m EMA9 recovery/slope confirmed")
    if q2_reclaim:
        reasons.append("2m EMA9 recovery confirmed")
    if vwap_reclaim:
        reasons.append("1m VWAP reclaimed (extra confirmation)")
    if phase == "EXTREME_WATCH":
        reasons.append("Extreme alone does not authorize a CALL; wait for capitulation context and price recovery")
    if capitulation and not confirmed:
        reasons.append("CALL remains armed only; fast price confirmation is incomplete")

    metrics = {
        "rsi15": rsi15,
        "close_z": None if close_z is None else round(close_z, 3),
        "wick_z": None if wick_z is None else round(wick_z, 3),
        "rvol15": rvol15,
        "hour_band_breach": hour_band_breach,
        "hour_rsi": None if one_hour is None else one_hour.rsi14,
        "rebound_atr": round(rebound_atr, 3),
        "ema20_reclaim": ema20_reclaim,
        "ema9_reclaim": ema9_reclaim,
        "q2_reclaim": q2_reclaim,
        "rsi_recovery": rsi_recovery,
        "vwap_reclaim": vwap_reclaim,
        "capitulation": capitulation,
    }
    return ExtremeBullishReversalAssessment(phase, round(score, 1), bool(rsi_extreme and band_extreme), authorized, tuple(reasons), metrics)


def _timeframe(snapshot: LiveMarketSnapshot, name: str) -> TimeframeContextSnapshot | None:
    context = snapshot.context_v2
    if context is None:
        return None
    target = name.upper()
    for item in context.timeframes:
        if item.timeframe.upper() == target:
            return item
    return None


def _bollinger_z(value: float | None, sma20: float | None, lower: float | None) -> float | None:
    if value is None or sma20 is None or lower is None:
        return None
    std = (float(sma20) - float(lower)) / 2.0
    if std <= 0:
        return None
    return (float(value) - float(sma20)) / std
