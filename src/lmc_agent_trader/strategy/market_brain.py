from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..market_clock import as_eastern
from ..models import IndicatorSnapshot, LiveMarketSnapshot


@dataclass(frozen=True)
class MarketBrainAssessment:
    """Stateful interpretation of the chart's dominant structure.

    The assessment separates the durable trend from temporary execution-timeframe
    weakness. A normal pullback inside an intact 15m/5m trend is not allowed to
    flip the market bias by itself.
    """

    primary_trend: str
    phase: str
    confidence: float
    structure_intact: bool
    entry_side: str
    entry_ready: bool
    waiting_for: str
    invalidation_level: float | None
    reversal_count: int
    reasons: tuple[str, ...]
    state: dict[str, Any]

    @property
    def display_bias(self) -> str:
        return self.phase.replace("_", " ")


def assess_market_structure(
    snapshot: LiveMarketSnapshot,
    previous_state: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> MarketBrainAssessment:
    """Interpret trend -> phase -> entry, with hysteresis between refreshes.

    The 15m chart establishes the durable intraday direction, the 5m chart
    validates structure, and the 2m/1m charts identify pullback and resumption.
    Reversal requires an actual structure break plus higher-timeframe agreement,
    not merely a few red or green candles.
    """

    cfg = config or {}
    previous = previous_state if isinstance(previous_state, dict) else {}
    previous = _same_session_state(previous, snapshot.collected_at)
    q1 = snapshot.qqq_1m
    q2 = snapshot.qqq_2m or q1
    q5 = snapshot.qqq_5m
    q15 = snapshot.qqq_15m or q5
    price = float(snapshot.qqq_quote.price)
    atr = max(float(q5.atr14 or q1.atr14 or 0.01), 0.01)
    buffer = atr * float(cfg.get("market_brain_structure_buffer_atr", 0.10))
    structure_max_age_minutes = max(
        5.0, float(cfg.get("market_brain_structure_max_age_minutes", 30.0))
    )

    bull_invalidation, bear_invalidation, bull_broken, bear_broken = _structure_levels(
        snapshot, q5, q15, buffer, structure_max_age_minutes
    )

    bull_score = _direction_score("BULL", price, q1, q2, q5, q15, bull_broken)
    bear_score = _direction_score("BEAR", price, q1, q2, q5, q15, bear_broken)
    previous_trend = str(previous.get("primary_trend", "RANGE")).upper()
    previous_phase = str(previous.get("phase", "RANGE")).upper()
    prior_reversal_count = int(previous.get("reversal_count", 0) or 0)
    reversal_required = max(1, int(cfg.get("market_brain_reversal_confirmations", 2)))

    session_score = None if snapshot.context_v2 is None else float(snapshot.context_v2.session_score)
    execution_score = None if snapshot.context_v2 is None else float(snapshot.context_v2.execution_score)
    bull_reversal_evidence = _confirmed_reversal_evidence(
        "BULL", price, q5, q15, bull_broken, session_score=session_score
    )
    bear_reversal_evidence = _confirmed_reversal_evidence(
        "BEAR", price, q5, q15, bear_broken, session_score=session_score
    )
    bull_release_evidence = _trend_release_evidence(
        "BULL", price, q2, q5, q15, bull_broken, execution_score=execution_score
    )
    bear_release_evidence = _trend_release_evidence(
        "BEAR", price, q2, q5, q15, bear_broken, execution_score=execution_score
    )

    trend = previous_trend if previous_trend in {"BULL", "BEAR"} else "RANGE"
    reversal_count = 0
    released_to_range = False

    if trend == "BULL":
        # Releasing an invalidated thesis is intentionally easier than declaring
        # the opposite trend. A durable bull can first fall back to RANGE when
        # 5m structure is broken and 2m/5m execution has clearly turned down,
        # even while the slower 1h/30m/15m session score is still catching up.
        reversal_count = prior_reversal_count + 1 if bull_release_evidence else 0
        if reversal_count >= reversal_required:
            trend = "BEAR" if bull_reversal_evidence and bear_score >= 55.0 else "RANGE"
            released_to_range = trend == "RANGE"
            reversal_count = 0
    elif trend == "BEAR":
        reversal_count = prior_reversal_count + 1 if bear_release_evidence else 0
        if reversal_count >= reversal_required:
            trend = "BULL" if bear_reversal_evidence and bull_score >= 55.0 else "RANGE"
            released_to_range = trend == "RANGE"
            reversal_count = 0
    else:
        establish = float(cfg.get("market_brain_establish_score", 55.0))
        edge = float(cfg.get("market_brain_establish_edge", 10.0))
        if bull_score >= establish and bull_score >= bear_score + edge:
            trend = "BULL"
        elif bear_score >= establish and bear_score >= bull_score + edge:
            trend = "BEAR"

    # A fresh chart can establish a clear trend even without persisted state.
    if trend == "RANGE" and not released_to_range:
        if bull_score >= 68.0 and bull_score >= bear_score + 15.0:
            trend = "BULL"
        elif bear_score >= 68.0 and bear_score >= bull_score + 15.0:
            trend = "BEAR"

    phase, entry_side, entry_ready, waiting_for, structure_intact, invalidation, reasons = _phase_and_entry(
        trend=trend,
        previous_phase=previous_phase,
        price=price,
        q1=q1,
        q2=q2,
        q5=q5,
        q15=q15,
        bull_score=bull_score,
        bear_score=bear_score,
        bull_broken=bull_broken,
        bear_broken=bear_broken,
        bull_invalidation=bull_invalidation,
        bear_invalidation=bear_invalidation,
        atr=atr,
        config=cfg,
    )

    directional_score = bull_score if trend == "BULL" else bear_score if trend == "BEAR" else max(bull_score, bear_score)
    confidence = max(0.0, min(100.0, directional_score - reversal_count * 8.0))
    started_at = previous.get("trend_started_at")
    if trend != previous_trend or not started_at:
        started_at = snapshot.collected_at.isoformat()

    state = {
        "primary_trend": trend,
        "phase": phase,
        "confidence": round(confidence, 1),
        "reversal_count": reversal_count,
        "trend_started_at": started_at,
        "updated_at": snapshot.collected_at.isoformat(),
        "entry_side": entry_side,
        "entry_ready": bool(entry_ready),
        "invalidation_level": invalidation,
        "bull_score": round(bull_score, 1),
        "bear_score": round(bear_score, 1),
    }
    return MarketBrainAssessment(
        primary_trend=trend,
        phase=phase,
        confidence=round(confidence, 1),
        structure_intact=structure_intact,
        entry_side=entry_side,
        entry_ready=entry_ready,
        waiting_for=waiting_for,
        invalidation_level=invalidation,
        reversal_count=reversal_count,
        reasons=tuple(reasons),
        state=state,
    )


def _same_session_state(previous: dict[str, Any], current: datetime) -> dict[str, Any]:
    """Discard yesterday's trend memory before the new regular session."""
    if not previous:
        return {}
    raw = previous.get("updated_at")
    if not raw:
        return previous
    try:
        updated = datetime.fromisoformat(str(raw))
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=current.tzinfo)
        if as_eastern(updated).date() != as_eastern(current).date():
            return {}
    except Exception:
        return {}
    return previous


def _direction_score(
    side: str,
    price: float,
    q1: IndicatorSnapshot,
    q2: IndicatorSnapshot,
    q5: IndicatorSnapshot,
    q15: IndicatorSnapshot,
    structure_broken: bool,
) -> float:
    bullish = side == "BULL"

    def side_of(left: float, right: float) -> bool:
        return left > right if bullish else left < right

    def slope(frame: IndicatorSnapshot) -> bool:
        value = frame.ema9_slope
        return value is not None and (value > 0 if bullish else value < 0)

    score = 0.0
    score += 18.0 if side_of(q15.close, q15.vwap) else 0.0
    score += 18.0 if side_of(q15.ema9, q15.ema20) else 0.0
    score += 8.0 if slope(q15) else 0.0
    score += 16.0 if side_of(q5.close, q5.vwap) else 0.0
    score += 12.0 if side_of(q5.ema9, q5.ema20) else 0.0
    score += 8.0 if slope(q5) else 0.0
    score += 7.0 if side_of(price, q15.ema20) else 0.0
    score += 5.0 if side_of(q2.close, q2.ema20) else 0.0
    score += 4.0 if side_of(q1.close, q1.ema20) else 0.0
    score += 4.0 if not structure_broken else 0.0
    return min(100.0, score)


def _structure_levels(
    snapshot: LiveMarketSnapshot,
    q5: IndicatorSnapshot,
    q15: IndicatorSnapshot,
    buffer: float,
    max_age_minutes: float,
) -> tuple[float | None, float | None, bool, bool]:
    structure = snapshot.qqq_5m_structure
    completed_close = q5.close
    bull_reference = None
    bear_reference = None
    if structure is not None:
        if structure.latest_completed_close is not None:
            completed_close = float(structure.latest_completed_close)
        if _structure_reference_is_fresh(
            structure.latest_higher_low_at, snapshot.collected_at, max_age_minutes
        ):
            bull_reference = structure.latest_higher_low
        if _structure_reference_is_fresh(
            structure.latest_lower_high_at, snapshot.collected_at, max_age_minutes
        ):
            bear_reference = structure.latest_lower_high

    bull_invalidation = (
        float(bull_reference) - buffer
        if bull_reference is not None
        else min(float(q5.vwap), float(q15.ema20)) - buffer
    )
    bear_invalidation = (
        float(bear_reference) + buffer
        if bear_reference is not None
        else max(float(q5.vwap), float(q15.ema20)) + buffer
    )
    bull_broken = completed_close < bull_invalidation
    bear_broken = completed_close > bear_invalidation
    return bull_invalidation, bear_invalidation, bull_broken, bear_broken


def _structure_reference_is_fresh(
    confirmed_at: datetime | None,
    current: datetime,
    max_age_minutes: float,
) -> bool:
    """Keep old synthetic/test snapshots compatible while expiring live pivots.

    Live structure snapshots carry pivot timestamps. Once a 5m pivot is older
    than the configured window it can remain useful as chart context, but it no
    longer gets to act as the authoritative entry/invalidation anchor.
    """
    if confirmed_at is None:
        return True
    try:
        candidate = confirmed_at
        if candidate.tzinfo is None:
            candidate = candidate.replace(tzinfo=current.tzinfo)
        return max(0.0, (current - candidate).total_seconds()) <= max_age_minutes * 60.0
    except Exception:
        return False


def _trend_release_evidence(
    current_trend: str,
    price: float,
    q2: IndicatorSnapshot,
    q5: IndicatorSnapshot,
    q15: IndicatorSnapshot,
    structure_broken: bool,
    *,
    execution_score: float | None = None,
) -> bool:
    """Detect when the existing durable thesis should be released to RANGE.

    This is deliberately weaker than a full trend reversal. The old thesis is
    no longer authoritative after a completed 5m structure break plus opposing
    2m/5m execution and at least a challenged 15m chart. The session context is
    allowed to lag; it is still required by the normal entry authority before a
    new countertrend position can be opened.
    """
    if not structure_broken:
        return False

    if current_trend == "BULL":
        q2_opposes = q2.close < q2.ema20 and (q2.close < q2.vwap or q2.ema9 < q2.ema20)
        q5_opposes = q5.close < q5.vwap and (
            q5.ema9 < q5.ema20 or (q5.ema9_slope is not None and q5.ema9_slope < 0)
        )
        q15_challenged = (
            q15.close < q15.vwap
            or q15.ema9 < q15.ema20
            or (q15.ema9_slope is not None and q15.ema9_slope < 0)
        )
        execution_confirms = execution_score is None or execution_score <= -25.0
        return q2_opposes and q5_opposes and q15_challenged and execution_confirms and price < q5.vwap

    q2_opposes = q2.close > q2.ema20 and (q2.close > q2.vwap or q2.ema9 > q2.ema20)
    q5_opposes = q5.close > q5.vwap and (
        q5.ema9 > q5.ema20 or (q5.ema9_slope is not None and q5.ema9_slope > 0)
    )
    q15_challenged = (
        q15.close > q15.vwap
        or q15.ema9 > q15.ema20
        or (q15.ema9_slope is not None and q15.ema9_slope > 0)
    )
    execution_confirms = execution_score is None or execution_score >= 25.0
    return q2_opposes and q5_opposes and q15_challenged and execution_confirms and price > q5.vwap


def _confirmed_reversal_evidence(
    current_trend: str,
    price: float,
    q5: IndicatorSnapshot,
    q15: IndicatorSnapshot,
    structure_broken: bool,
    *,
    session_score: float | None = None,
) -> bool:
    """Require real higher-timeframe confirmation before flipping durable trend.

    A completed 5m structure break is necessary but no longer sufficient. The
    15m chart and 5m chart must both confirm the new direction. When the
    1h/30m/15m session context is available it must also have crossed into the
    new direction. This prevents a normal execution-timeframe pullback from
    relabeling the entire market and launching a countertrend option trade.
    """
    if current_trend == "BULL":
        fifteen_bearish = q15.close < q15.vwap and q15.ema9 < q15.ema20
        five_bearish = q5.close < q5.vwap and q5.ema9 < q5.ema20
        session_confirms = session_score is None or session_score <= -15.0
        return structure_broken and fifteen_bearish and five_bearish and session_confirms and price < q5.vwap
    fifteen_bullish = q15.close > q15.vwap and q15.ema9 > q15.ema20
    five_bullish = q5.close > q5.vwap and q5.ema9 > q5.ema20
    session_confirms = session_score is None or session_score >= 15.0
    return structure_broken and fifteen_bullish and five_bullish and session_confirms and price > q5.vwap


def _phase_and_entry(
    *,
    trend: str,
    previous_phase: str,
    price: float,
    q1: IndicatorSnapshot,
    q2: IndicatorSnapshot,
    q5: IndicatorSnapshot,
    q15: IndicatorSnapshot,
    bull_score: float,
    bear_score: float,
    bull_broken: bool,
    bear_broken: bool,
    bull_invalidation: float | None,
    bear_invalidation: float | None,
    atr: float,
    config: dict[str, Any],
) -> tuple[str, str, bool, str, bool, float | None, list[str]]:
    if trend == "RANGE":
        return (
            "RANGE",
            "NONE",
            False,
            "A durable 15m/5m trend must establish before entry",
            False,
            None,
            [f"No durable direction: bull {bull_score:.0f}, bear {bear_score:.0f}"],
        )

    bull = trend == "BULL"
    side = "CALL" if bull else "PUT"
    invalidation = bull_invalidation if bull else bear_invalidation
    broken = bull_broken if bull else bear_broken
    structure_intact = not broken

    def aligned(frame: IndicatorSnapshot) -> bool:
        if bull:
            return frame.close > frame.vwap and frame.ema9 > frame.ema20
        return frame.close < frame.vwap and frame.ema9 < frame.ema20

    def supportive(frame: IndicatorSnapshot) -> bool:
        if bull:
            return frame.close > frame.ema20 and frame.close > frame.vwap
        return frame.close < frame.ema20 and frame.close < frame.vwap

    def slope_support(frame: IndicatorSnapshot) -> bool:
        if frame.ema9_slope is None:
            return False
        return frame.ema9_slope > 0 if bull else frame.ema9_slope < 0

    q15_support = supportive(q15) or aligned(q15)
    q5_support = supportive(q5) or aligned(q5)
    q1_aligned = aligned(q1)
    q2_aligned = aligned(q2)
    q5_aligned = aligned(q5)
    lower_aligned_count = sum((q1_aligned, q2_aligned, q5_aligned))

    if bull:
        two_minute_weakness = q2.ema9 < q2.ema20 or (q2.ema9_slope is not None and q2.ema9_slope < 0)
        micro_weakness = q1.ema9 < q1.ema20 or (q1.ema9_slope is not None and q1.ema9_slope < 0)
        lower_weakness = two_minute_weakness or (micro_weakness and not q2_aligned)
        held_value = price >= q5.vwap - atr * float(config.get("market_brain_pullback_vwap_buffer_atr", 0.15))
        reclaim = price > q2.ema9 and slope_support(q2) and (q1.close > q1.ema9 or q5.close > q5.ema9)
    else:
        two_minute_weakness = q2.ema9 > q2.ema20 or (q2.ema9_slope is not None and q2.ema9_slope > 0)
        micro_weakness = q1.ema9 > q1.ema20 or (q1.ema9_slope is not None and q1.ema9_slope > 0)
        lower_weakness = two_minute_weakness or (micro_weakness and not q2_aligned)
        held_value = price <= q5.vwap + atr * float(config.get("market_brain_pullback_vwap_buffer_atr", 0.15))
        reclaim = price < q2.ema9 and slope_support(q2) and (q1.close < q1.ema9 or q5.close < q5.ema9)

    was_pullback = previous_phase in {f"{trend}_PULLBACK", f"{trend}_REVERSAL_WATCH"}
    continuation = was_pullback and reclaim and structure_intact and q15_support

    direction_word = "bullish" if bull else "bearish"
    support_word = "above" if bull else "below"
    reasons = [
        f"15m structure remains {direction_word}",
        f"5m value is {support_word} VWAP" if held_value else "5m value support is being tested",
        f"Execution alignment {lower_aligned_count}/3",
    ]

    if broken:
        return (
            f"{trend}_REVERSAL_WATCH",
            "NONE",
            False,
            "Wait for confirmed reversal or a reclaim of broken 5m structure",
            False,
            invalidation,
            reasons + [f"Completed 5m structure crossed invalidation ${invalidation:.2f}"],
        )

    if continuation:
        return (
            f"{trend}_CONTINUATION",
            side,
            True,
            "Trend continuation confirmed",
            True,
            invalidation,
            reasons + ["2m momentum resumed after an intact pullback; 1m used only as timing confirmation"],
        )

    if q15_support and structure_intact and lower_weakness and held_value:
        return (
            f"{trend}_PULLBACK",
            side,
            False,
            f"Wait for 2m {direction_word} reclaim/resumption while 15m/5m structure stays intact",
            True,
            invalidation,
            reasons + ["Short-term weakness is classified as a pullback, not a trend reversal"],
        )

    min_alignment = max(2, int(config.get("market_brain_impulse_min_aligned_timeframes", 2)))
    impulse_ready = q15_support and q5_support and q2_aligned and q5_aligned and lower_aligned_count >= min_alignment
    if impulse_ready:
        phase = f"{trend}_CONTINUATION" if was_pullback else f"{trend}_IMPULSE"
        return (
            phase,
            side,
            True,
            "Execution timeframes are aligned with the durable trend",
            True,
            invalidation,
            reasons + [f"{lower_aligned_count}/3 execution timeframes aligned"],
        )

    return (
        f"{trend}_PULLBACK" if q15_support and structure_intact else f"{trend}_REVERSAL_WATCH",
        side,
        False,
        f"Wait for 2m {direction_word} resumption without breaking 5m structure",
        structure_intact,
        invalidation,
        reasons + ["Durable trend retained; execution trigger not ready"],
    )
