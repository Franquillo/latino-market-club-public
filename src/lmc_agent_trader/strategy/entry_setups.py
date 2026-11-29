from __future__ import annotations

import math
from typing import Any, Iterable

from ..models import AgentDecision, EntrySetupAssessment, LiveMarketSnapshot, MarketRegimeAssessment


CONTEXT_ONLY_SETUPS = {"MARKET_STRUCTURE_BRAIN", "TREND_FOLLOW"}

SETUP_DISPLAY_NAMES = {
    "MARKET_STRUCTURE_BRAIN": "Market Structure Brain",
    "TREND_FOLLOW": "Chart Trend Follow",
    "EMA_PULLBACK": "EMA Pullback + Momentum Reset",
    "VWAP_RECLAIM": "VWAP Reclaim / Rejection",
    "BREAKOUT_RETEST": "Breakout & Retest",
    "FAILED_RETEST_CONTINUATION": "Breakdown/Breakout Failed Retest",
    "OPENING_RANGE_RETEST": "Opening Range Break & Retest",
    "SQUEEZE_RELEASE": "Multi-Timeframe Squeeze Release",
    "LEVEL_REJECTION": "Higher-Timeframe Level Rejection",
    "EXTREME_BULLISH_REVERSAL": "Extreme Bullish Reversal",
}


def evaluate_entry_setups(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: Iterable[dict[str, Any]] = (),
    *,
    strategy_config: dict[str, Any] | None = None,
    simulation_config: dict[str, Any] | None = None,
) -> tuple[EntrySetupAssessment, ...]:
    """Evaluate the primary chart-trend trigger plus optional named pattern modules."""
    strategy = strategy_config or {}
    simulation = simulation_config or {}
    side = (
        "CALL" if decision.action == "CALL SETUP"
        else "PUT" if decision.action == "PUT SETUP"
        else "CALL" if decision.primary_trend == "BULL"
        else "PUT" if decision.primary_trend == "BEAR"
        else "NONE"
    )
    enabled = strategy.get("entry_setups", {})
    history_rows = list(history)
    previous = history_rows[0] if history_rows else None

    if side == "NONE":
        return tuple(_inactive(name, "No qualified CALL or PUT setup") for name in SETUP_DISPLAY_NAMES)

    assessments: list[EntrySetupAssessment] = [
        _market_structure_brain(snapshot, decision, regime, history_rows, previous, side, strategy, simulation),
        _trend_follow(snapshot, decision, regime, history_rows, previous, side, strategy, simulation),
    ]
    reversal_flags = strategy.get("entry_setups", {})
    if not isinstance(reversal_flags, dict) or bool(reversal_flags.get("EXTREME_BULLISH_REVERSAL", True)):
        assessments.append(_extreme_bullish_reversal(snapshot, decision, regime, history_rows, previous, side, strategy, simulation))
    if not bool(simulation.get("entry_library_enabled", True)):
        return tuple(assessments)

    for name, evaluator in (
        ("EMA_PULLBACK", _ema_pullback),
        ("VWAP_RECLAIM", _vwap_reclaim),
        ("BREAKOUT_RETEST", _breakout_retest),
        ("FAILED_RETEST_CONTINUATION", _failed_retest_continuation),
        ("OPENING_RANGE_RETEST", _opening_range_retest),
        ("SQUEEZE_RELEASE", _squeeze_release),
        ("LEVEL_REJECTION", _level_rejection),
    ):
        if isinstance(enabled, dict) and not bool(enabled.get(name, True)):
            assessments.append(_inactive(name, "Disabled in Configuration Center", side))
            continue
        if regime.allowed_setups and name not in regime.allowed_setups:
            assessments.append(_inactive(name, f"Not preferred in {regime.name}", side))
            continue
        if name in regime.avoided_setups:
            assessments.append(_inactive(name, f"Avoided in {regime.name}", side))
            continue
        assessments.append(
            evaluator(snapshot, decision, regime, history_rows, previous, side, strategy, simulation)
        )
    return tuple(assessments)


def select_triggered_setup(
    assessments: Iterable[EntrySetupAssessment],
    *,
    require_tactical: bool = False,
) -> EntrySetupAssessment | None:
    """Return the highest-scoring triggered setup.

    Market Structure Brain and Chart Trend Follow describe direction/context.
    When ``require_tactical`` is enabled, they cannot independently open a
    position; a named execution pattern must trigger as well.
    """
    triggered = [
        item for item in assessments
        if item.triggered and (not require_tactical or item.name not in CONTEXT_ONLY_SETUPS)
    ]
    return max(triggered, key=lambda item: item.score) if triggered else None


def _market_structure_brain(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    """Expose the durable trend/pullback/continuation state as the primary setup."""
    expected_side = "CALL" if decision.primary_trend == "BULL" else "PUT" if decision.primary_trend == "BEAR" else "NONE"
    if expected_side == "NONE" or side != expected_side:
        return _assessment(
            "MARKET_STRUCTURE_BRAIN", side, "INACTIVE", decision.trend_confidence,
            "No durable 15m/5m trend is active",
            "Wait for a durable bull or bear structure",
        )

    invalidation = (
        "not available" if decision.trend_invalidation_level is None
        else f"${decision.trend_invalidation_level:.2f}"
    )
    detail = (
        f"{decision.market_phase.replace('_', ' ')} · confidence {decision.trend_confidence:.0f}/100 · "
        f"structure {'intact' if decision.trend_structure_intact else 'challenged'} · invalidation {invalidation}"
    )
    reason = "; ".join(decision.trend_reasons) or "Durable chart structure assessment"

    if decision.trend_entry_ready and decision.action in {"CALL SETUP", "PUT SETUP"}:
        return _assessment(
            "MARKET_STRUCTURE_BRAIN", side, "TRIGGERED", max(90.0, decision.trend_confidence),
            reason, trigger=detail,
        )
    if decision.trend_structure_intact and decision.market_phase.endswith("PULLBACK"):
        return _assessment(
            "MARKET_STRUCTURE_BRAIN", side, "ARMED", max(70.0, decision.trend_confidence),
            reason, decision.trend_waiting_for or "Wait for 1m trend resumption",
        )
    if decision.trend_structure_intact:
        return _assessment(
            "MARKET_STRUCTURE_BRAIN", side, "ARMED", decision.trend_confidence,
            reason, decision.trend_waiting_for or "Wait for execution confirmation",
        )
    return _assessment(
        "MARKET_STRUCTURE_BRAIN", side, "INACTIVE", decision.trend_confidence,
        reason, decision.trend_waiting_for or "Wait for structure repair or confirmed reversal",
    )


def _trend_follow(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    """Primary fast context: 2m leads, 5m confirms, 1m fine-tunes timing.

    v1.8.5 deliberately prevents a single noisy 1m wiggle from vetoing an
    otherwise qualified QQQ continuation. The 1m chart still improves timing
    and score, but the 2m chart is the primary execution authority.
    """
    if not bool(simulation.get("trend_follow_entry_enabled", True)):
        return _assessment("TREND_FOLLOW", side, "INACTIVE", 0.0, "Chart-trend entry is disabled")

    q1 = snapshot.qqq_1m
    q2 = snapshot.qqq_2m or q1
    q5 = snapshot.qqq_5m
    # Count all fast charts for context, but 2m is mandatory and 1m is never
    # a standalone veto. A lagging 5m EMA is acceptable when 5m market
    # structure itself remains intact and 1m confirms the 2m resumption.
    primary_frames = [("1m", q1), ("2m", q2), ("5m", q5)]

    def aligned(frame) -> bool:
        if side == "CALL":
            return frame.close > frame.vwap and frame.ema9 > frame.ema20
        return frame.close < frame.vwap and frame.ema9 < frame.ema20

    primary_alignment = [(name, aligned(frame)) for name, frame in primary_frames]
    aligned_names = [name for name, passed in primary_alignment if passed]
    required = min(len(primary_frames), max(2, int(simulation.get("trend_follow_min_aligned_timeframes", 2))))
    enough_alignment = len(aligned_names) >= required
    two_minute_aligned = aligned(q2)
    one_minute_aligned = aligned(q1)
    price = float(snapshot.qqq_quote.price)
    vwap_ok = price > q2.vwap if side == "CALL" else price < q2.vwap
    structure_ok = _structure_intact(snapshot, side, strategy)

    slope_values = [frame.ema9_slope for _, frame in primary_frames if frame.ema9_slope is not None]
    if side == "CALL":
        slope_support = not slope_values or sum(value > 0 for value in slope_values) >= max(1, len(slope_values) // 2)
    else:
        slope_support = not slope_values or sum(value < 0 for value in slope_values) >= max(1, len(slope_values) // 2)
    adx = q5.adx14 or 0.0
    rvol = q5.relative_volume or 0.0
    expansion = q5.atr_expansion or 0.0
    momentum_support = slope_support or adx >= 22.0 or rvol >= 1.0 or expansion >= 1.0

    score = (
        40.0 * min(1.0, len(aligned_names) / max(1, required))
        + 25.0 * two_minute_aligned
        + 5.0 * one_minute_aligned
        + 10.0 * vwap_ok
        + 15.0 * structure_ok
        + 5.0 * momentum_support
    )
    alignment_text = ", ".join(f"{name} {'aligned' if passed else 'not aligned'}" for name, passed in primary_alignment)
    detail = (
        f"{alignment_text}; 1m {'confirms' if one_minute_aligned else 'is noisy/mixed'}; "
        f"price ${price:.2f} vs 2m VWAP ${q2.vwap:.2f}; "
        f"ADX {adx:.1f}; RVOL {rvol:.2f}; ATR expansion {expansion:.2f}x"
    )

    if enough_alignment and two_minute_aligned and vwap_ok and structure_ok:
        return _assessment(
            "TREND_FOLLOW", side, "TRIGGERED", score,
            f"Qualified {side} decision with 2m primary execution and intact 5m structure",
            trigger=detail,
        )
    if enough_alignment or two_minute_aligned or one_minute_aligned:
        missing: list[str] = []
        if not enough_alignment:
            missing.append(f"{required} aligned execution timeframes")
        if not two_minute_aligned:
            missing.append("2m trend alignment")
        if not vwap_ok:
            missing.append("price on the trend side of 2m VWAP")
        if not structure_ok:
            missing.append("intact 5m structure")
        return _assessment(
            "TREND_FOLLOW", side, "ARMED", score, detail,
            " and ".join(missing) or "2m trend continuation",
        )
    return _assessment(
        "TREND_FOLLOW", side, "INACTIVE", score, detail,
        f"At least {required} aligned execution timeframes are required and 2m must be one of them",
    )

def _extreme_bullish_reversal(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    state = decision.market_brain_state.get("extreme_bullish_reversal", {})
    if side != "CALL" or not isinstance(state, dict):
        return _assessment(
            "EXTREME_BULLISH_REVERSAL", side, "INACTIVE", 0.0,
            "Extreme reversal authority is bullish-only",
            "Wait for a qualified bullish capitulation",
        )
    phase = str(state.get("phase", "INACTIVE"))
    score = float(state.get("score", 0.0) or 0.0)
    reasons = state.get("reasons", [])
    detail = "; ".join(str(item) for item in reasons[:6]) or "No extreme reversal evidence"
    if bool(state.get("authorized")) and phase == "CONFIRMED":
        return _assessment(
            "EXTREME_BULLISH_REVERSAL", "CALL", "TRIGGERED", max(90.0, score),
            "Capitulation extreme confirmed by 1m/2m recovery; countertrend CALL authority granted",
            trigger=detail,
        )
    if bool(state.get("active")):
        return _assessment(
            "EXTREME_BULLISH_REVERSAL", "CALL", "ARMED", score, detail,
            "1m EMA20 + EMA9 recovery, 2m EMA9 recovery, RSI recovery and a material rebound from the low",
        )
    return _assessment(
        "EXTREME_BULLISH_REVERSAL", "CALL", "INACTIVE", score, detail,
        "15m RSI/Bollinger/volume capitulation with 1h lower-band confirmation",
    )


def _ema_pullback(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    q1, q2, q5 = snapshot.qqq_1m, snapshot.qqq_2m or snapshot.qqq_1m, snapshot.qqq_5m
    price = snapshot.qqq_quote.price
    tolerance = float(simulation.get("pullback_ema_tolerance_percent", 0.15)) / 100.0
    distances = {
        "1m EMA9": abs(price / max(q1.ema9, 0.01) - 1.0),
        "2m EMA9": abs(price / max(q2.ema9, 0.01) - 1.0),
        "5m EMA9": abs(price / max(q5.ema9, 0.01) - 1.0),
    }
    nearest_name, nearest_distance = min(distances.items(), key=lambda item: item[1])
    near_ema = nearest_distance <= tolerance
    rsi2 = q2.rsi14 if q2.rsi14 is not None else 50.0
    rsi5 = q5.rsi14 if q5.rsi14 is not None else 50.0
    call_rsi2 = float(strategy.get("ema_pullback_call_2m_rsi_max", 38.0))
    call_rsi5 = float(strategy.get("ema_pullback_call_5m_rsi_max", 45.0))
    put_rsi2 = float(strategy.get("ema_pullback_put_2m_rsi_min", 62.0))
    put_rsi5 = float(strategy.get("ema_pullback_put_5m_rsi_min", 55.0))
    momentum_reset = (rsi2 <= call_rsi2 or rsi5 <= call_rsi5) if side == "CALL" else (rsi2 >= put_rsi2 or rsi5 >= put_rsi5)
    trend_ok = (q5.ema9 > q5.ema20 and q5.close > q5.vwap) if side == "CALL" else (q5.ema9 < q5.ema20 and q5.close < q5.vwap)
    structure_ok = _structure_intact(snapshot, side, strategy)

    previous_price = _deep_number(previous, "qqq_quote", "price")
    previous_ema9 = _deep_number(previous, "qqq_1m", "ema9")
    previous_high = _deep_number(previous, "qqq_1m", "last_high")
    previous_low = _deep_number(previous, "qqq_1m", "last_low")
    if side == "CALL":
        reclaim = previous_price is not None and previous_ema9 is not None and previous_price <= previous_ema9 and price > q1.ema9
        break_confirmation = previous_high is None or price >= previous_high
    else:
        reclaim = previous_price is not None and previous_ema9 is not None and previous_price >= previous_ema9 and price < q1.ema9
        break_confirmation = previous_low is None or price <= previous_low
    confirmed = reclaim and break_confirmation

    score = 25.0 * trend_ok + 20.0 * structure_ok + 20.0 * near_ema + 20.0 * momentum_reset + 15.0 * confirmed
    detail = f"{nearest_name} distance {nearest_distance*100:.2f}%; 2m RSI {rsi2:.1f}; 5m RSI {rsi5:.1f}"
    if trend_ok and structure_ok and near_ema and momentum_reset and confirmed:
        return _assessment("EMA_PULLBACK", side, "TRIGGERED", score, "Trend pullback reset and 1m reclaim confirmed", trigger=detail)
    if trend_ok and structure_ok and (near_ema or momentum_reset):
        waiting = "1m EMA9 reclaim plus break of the reclaim candle" if not confirmed else "pullback to reach an EMA zone"
        return _assessment("EMA_PULLBACK", side, "ARMED", score, detail, waiting)
    return _assessment("EMA_PULLBACK", side, "INACTIVE", score, detail, "Trend, structure, EMA proximity and RSI reset must align")


def _vwap_reclaim(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    q1, q2, q5 = snapshot.qqq_1m, snapshot.qqq_2m or snapshot.qqq_1m, snapshot.qqq_5m
    price = snapshot.qqq_quote.price
    previous_price = _deep_number(previous, "qqq_quote", "price")
    previous_vwap = _deep_number(previous, "qqq_1m", "vwap")
    structure_ok = _structure_intact(snapshot, side, strategy)
    if side == "CALL":
        crossed = previous_price is not None and previous_vwap is not None and previous_price <= previous_vwap and price > q1.vwap
        hold = price > q1.ema9 and q2.close >= q2.ema9 and q5.close >= q5.ema20
    else:
        crossed = previous_price is not None and previous_vwap is not None and previous_price >= previous_vwap and price < q1.vwap
        hold = price < q1.ema9 and q2.close <= q2.ema9 and q5.close <= q5.ema20
    score = 35.0 * structure_ok + 35.0 * crossed + 30.0 * hold
    detail = f"QQQ ${price:.2f}; 1m VWAP ${q1.vwap:.2f}; structure {'intact' if structure_ok else 'broken'}"
    if crossed and hold and structure_ok:
        return _assessment("VWAP_RECLAIM", side, "TRIGGERED", score, "VWAP reclaimed and held with short-timeframe confirmation", trigger=detail)
    near = abs(price / max(q1.vwap, 0.01) - 1.0) <= float(strategy.get("vwap_reclaim_arm_distance_percent", 0.20)) / 100.0
    if structure_ok and (near or crossed):
        return _assessment("VWAP_RECLAIM", side, "ARMED", score, detail, "Completed reclaim and one-minute hold")
    return _assessment("VWAP_RECLAIM", side, "INACTIVE", score, detail, "Price must test the opposite side of VWAP without breaking structure")


def _breakout_retest(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    lookback = int(simulation.get("breakout_lookback_snapshots", 5))
    historical_prices = [
        value for row in history[1 : lookback + 2]
        if (value := _deep_number(row, "qqq_quote", "price")) is not None
    ]
    q1, q5 = snapshot.qqq_1m, snapshot.qqq_5m
    price = snapshot.qqq_quote.price
    adx = q5.adx14 or 0.0
    rvol = q5.relative_volume or 0.0
    min_adx = float(simulation.get("breakout_requires_adx", 25.0))
    min_rvol = float(simulation.get("breakout_requires_rvol", 0.9))
    strong = str(decision.grade).startswith("STRONG")
    if len(historical_prices) < 3 or previous is None:
        return _assessment("BREAKOUT_RETEST", side, "INACTIVE", 0.0, "Not enough prior snapshots", "Build a recent range")
    range_high, range_low = max(historical_prices), min(historical_prices)
    previous_price = _deep_number(previous, "qqq_quote", "price")
    buffer = max(0.01, q1.atr14 * float(strategy.get("breakout_buffer_atr", 0.05)))
    retest_tolerance = max(0.01, q1.atr14 * float(strategy.get("breakout_retest_tolerance_atr", 0.20)))
    if side == "CALL":
        prior_breakout = previous_price is not None and previous_price > range_high + buffer
        retest_hold = price >= range_high - retest_tolerance and price > q1.ema9
        fresh_breakout = price > range_high + buffer
        level = range_high
    else:
        prior_breakout = previous_price is not None and previous_price < range_low - buffer
        retest_hold = price <= range_low + retest_tolerance and price < q1.ema9
        fresh_breakout = price < range_low - buffer
        level = range_low
    quality = strong and adx >= min_adx and rvol >= min_rvol
    score = 25.0 * strong + 20.0 * (adx >= min_adx) + 15.0 * (rvol >= min_rvol) + 20.0 * prior_breakout + 20.0 * retest_hold
    detail = f"Range level ${level:.2f}; ADX {adx:.1f}; RVOL {rvol:.2f}"
    if quality and prior_breakout and retest_hold:
        return _assessment("BREAKOUT_RETEST", side, "TRIGGERED", score, "Breakout occurred and the retest held", trigger=detail)
    if quality and fresh_breakout:
        return _assessment("BREAKOUT_RETEST", side, "ARMED", score, "Fresh breakout detected", "Retest and hold of the broken range", detail)
    if quality:
        return _assessment("BREAKOUT_RETEST", side, "ARMED", score, detail, "Breakout followed by a successful retest")
    return _assessment("BREAKOUT_RETEST", side, "INACTIVE", score, detail, "STRONG grade, ADX and relative volume are required")


def _failed_retest_continuation(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    """Require a real retest, rejection and local-structure continuation.

    This setup used to fire from a loose EMA touch plus short-term direction.
    It now requires the durable trend, session context, 5m trend and 1m/2m
    momentum to agree, then a fresh break through local structure.
    """
    q1, q2, q5 = snapshot.qqq_1m, snapshot.qqq_2m or snapshot.qqq_1m, snapshot.qqq_5m
    q15 = snapshot.qqq_15m or q5
    price = float(snapshot.qqq_quote.price)
    context = snapshot.context_v2
    execution_score = 0.0 if context is None else float(context.execution_score)
    session_score = 0.0 if context is None else float(context.session_score)
    sign = 1.0 if side == "CALL" else -1.0
    aligned_session = sign * session_score
    session_floor = float(strategy.get("failed_retest_min_session_score", 15.0))

    expected_trend = "BULL" if side == "CALL" else "BEAR"
    durable_trend_ok = decision.primary_trend == expected_trend and decision.trend_structure_intact
    session_ok = context is None or aligned_session >= session_floor
    if side == "PUT":
        five_minute_ok = q5.close < q5.vwap and q5.ema9 < q5.ema20
        fifteen_minute_ok = q15.close < q15.vwap or q15.ema9 < q15.ema20
    else:
        five_minute_ok = q5.close > q5.vwap and q5.ema9 > q5.ema20
        fifteen_minute_ok = q15.close > q15.vwap or q15.ema9 > q15.ema20
    trend_ok = durable_trend_ok and session_ok and five_minute_ok and fifteen_minute_ok

    previous_price = _deep_number(previous, "qqq_quote", "price")
    previous_high = _deep_number(previous, "qqq_1m", "last_high")
    previous_low = _deep_number(previous, "qqq_1m", "last_low")
    tolerance = max(q1.atr14 * float(strategy.get("failed_retest_tolerance_atr", 0.25)), 0.01)
    continuation_buffer = max(0.01, q1.atr14 * float(strategy.get("failed_retest_continuation_buffer_atr", 0.05)))

    if side == "PUT":
        tested = (q1.last_high or price) >= min(q1.ema9, q2.ema9) - tolerance
        slope_ok = (q1.ema9_slope or 0.0) < 0 and (q2.ema9_slope is None or q2.ema9_slope <= 0)
        rejected = price < q1.ema9 and q2.close < q2.ema9 and (q1.last_high or price) > price and slope_ok
        continuation = previous_low is not None and price <= previous_low - continuation_buffer
        fresh = previous_price is not None and price < previous_price
        level = max(q1.ema9, q2.ema9)
    else:
        tested = (q1.last_low or price) <= max(q1.ema9, q2.ema9) + tolerance
        slope_ok = (q1.ema9_slope or 0.0) > 0 and (q2.ema9_slope is None or q2.ema9_slope >= 0)
        rejected = price > q1.ema9 and q2.close > q2.ema9 and (q1.last_low or price) < price and slope_ok
        continuation = previous_high is not None and price >= previous_high + continuation_buffer
        fresh = previous_price is not None and price > previous_price
        level = min(q1.ema9, q2.ema9)

    score = (
        25.0 * trend_ok
        + 20.0 * tested
        + 25.0 * rejected
        + 25.0 * continuation
        + 5.0 * fresh
    )
    detail = (
        f"Retest zone ${level:.2f}; execution {execution_score:+.0f}; session {session_score:+.0f}; "
        f"local continuation {'confirmed' if continuation else 'not confirmed'}"
    )
    if trend_ok and tested and rejected and continuation and fresh:
        return _assessment(
            "FAILED_RETEST_CONTINUATION", side, "TRIGGERED", score,
            "Durable trend resumed after a failed retest and a fresh local-structure break",
            trigger=detail,
        )
    if trend_ok and (tested or rejected):
        waiting = "Fresh rejection close plus break through the prior 1m local structure"
        return _assessment("FAILED_RETEST_CONTINUATION", side, "ARMED", score, detail, waiting)
    return _assessment(
        "FAILED_RETEST_CONTINUATION", side, "INACTIVE", score, detail,
        "Durable trend, aligned session context, 5m confirmation and a failed retest are required",
    )


def _opening_range_retest(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    context = snapshot.context_v2
    levels = None if context is None else context.levels
    if levels is None:
        return _assessment("OPENING_RANGE_RETEST", side, "INACTIVE", 0.0, "Opening-range levels unavailable", "Build the first 15/30 minutes")
    high = levels.opening_range_30_high or levels.opening_range_15_high
    low = levels.opening_range_30_low or levels.opening_range_15_low
    if high is None or low is None:
        return _assessment("OPENING_RANGE_RETEST", side, "INACTIVE", 0.0, "Opening range incomplete", "Wait for opening range")
    q1, q5 = snapshot.qqq_1m, snapshot.qqq_5m
    price = snapshot.qqq_quote.price
    previous_price = _deep_number(previous, "qqq_quote", "price")
    buffer = max(0.01, q1.atr14 * float(strategy.get("opening_range_buffer_atr", 0.08)))
    tolerance = max(0.01, q1.atr14 * float(strategy.get("opening_range_retest_tolerance_atr", 0.25)))
    if side == "CALL":
        level = high
        broke = price > level + buffer or (previous_price is not None and previous_price > level + buffer)
        retest = (q1.last_low or price) <= level + tolerance and price >= level
        hold = price > q1.ema9 and q5.ema9 >= q5.ema20
    else:
        level = low
        broke = price < level - buffer or (previous_price is not None and previous_price < level - buffer)
        retest = (q1.last_high or price) >= level - tolerance and price <= level
        hold = price < q1.ema9 and q5.ema9 <= q5.ema20
    score = 35.0 * broke + 35.0 * retest + 30.0 * hold
    detail = f"Opening range level ${level:.2f}; buffer ${buffer:.2f}; retest tolerance ${tolerance:.2f}"
    if broke and retest and hold:
        return _assessment("OPENING_RANGE_RETEST", side, "TRIGGERED", score, "Opening-range break held on retest", trigger=detail)
    if broke:
        return _assessment("OPENING_RANGE_RETEST", side, "ARMED", score, detail, "Retest and hold of the opening-range level")
    return _assessment("OPENING_RANGE_RETEST", side, "INACTIVE", score, detail, "Opening range must break before a retest entry")


def _squeeze_release(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    context = snapshot.context_v2
    if context is None:
        return _assessment("SQUEEZE_RELEASE", side, "INACTIVE", 0.0, "Multi-timeframe squeeze context unavailable")
    sign = 1 if side == "CALL" else -1
    fired = [item for item in context.timeframes if item.squeeze_state.startswith("FIRED")]
    aligned = [item for item in fired if (item.momentum or 0.0) * sign > 0]
    q1, q5 = snapshot.qqq_1m, snapshot.qqq_5m
    trend = (q5.ema9 > q5.ema20 and q1.ema9 > q1.ema20) if side == "CALL" else (q5.ema9 < q5.ema20 and q1.ema9 < q1.ema20)
    volume = (q5.relative_volume or 0.0) >= float(strategy.get("squeeze_release_min_rvol", 0.80))
    expansion = (q5.atr_expansion or 0.0) >= float(strategy.get("squeeze_release_min_atr_expansion", 0.90))
    trigger = price_break = (snapshot.qqq_quote.price >= (q1.last_high or snapshot.qqq_quote.price)) if side == "CALL" else (snapshot.qqq_quote.price <= (q1.last_low or snapshot.qqq_quote.price))
    score = 35.0 * bool(aligned) + 25.0 * trend + 20.0 * volume + 15.0 * expansion + 5.0 * trigger
    detail = f"Fired {','.join(item.timeframe for item in aligned) or 'none'}; RVOL {q5.relative_volume or 0.0:.2f}; ATR expansion {q5.atr_expansion or 0.0:.2f}x"
    if aligned and trend and volume and expansion and trigger:
        return _assessment("SQUEEZE_RELEASE", side, "TRIGGERED", score, "Squeeze released with trend, volume and expansion", trigger=detail)
    if aligned or context.compression_timeframes:
        return _assessment("SQUEEZE_RELEASE", side, "ARMED", score, detail, "Aligned squeeze release plus price confirmation")
    return _assessment("SQUEEZE_RELEASE", side, "INACTIVE", score, detail, "No active or newly released squeeze")


def _level_rejection(
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    regime: MarketRegimeAssessment,
    history: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    side: str,
    strategy: dict[str, Any],
    simulation: dict[str, Any],
) -> EntrySetupAssessment:
    """Only trigger on important levels after a genuine rejection confirmation."""
    context = snapshot.context_v2
    levels = None if context is None else context.levels
    if levels is None:
        return _assessment("LEVEL_REJECTION", side, "INACTIVE", 0.0, "Reference levels unavailable")

    q1, q2 = snapshot.qqq_1m, snapshot.qqq_2m or snapshot.qqq_1m
    q5 = snapshot.qqq_5m
    q15 = snapshot.qqq_15m or q5
    price = float(snapshot.qqq_quote.price)
    atr = max(0.01, float(q1.atr14 or q5.atr14 or 0.01))
    tolerance = max(0.01, atr * float(strategy.get("level_rejection_tolerance_atr", 0.20)))
    move_required = atr * float(strategy.get("level_rejection_min_move_away_atr", 0.12))
    allowed_timeframes = {
        str(value).upper()
        for value in strategy.get("level_rejection_allowed_timeframes", ["DAILY", "WEEKLY", "MONTHLY"])
    }

    if side == "CALL":
        candidates = [
            item for item in levels.reaction_levels
            if item.timeframe.upper() in allowed_timeframes and item.value <= price + tolerance
        ]
        level = max(candidates, key=lambda item: item.value, default=None)
        touched = level is not None and (q1.last_low or price) <= level.value + tolerance
        move_away = level is not None and price >= level.value + move_required
        slope_ok = (q1.ema9_slope or 0.0) > 0 and (q2.ema9_slope is None or q2.ema9_slope >= 0)
        rejected = level is not None and price > level.value and q1.close > q1.ema9 and q2.close >= q2.ema9 and slope_ok
        previous_high = _deep_number(previous, "qqq_1m", "last_high")
        structure_confirmed = previous_high is not None and price > previous_high
        session_aligned = float(context.session_score)
        expected_trend = "BULL"
        fifteen_ok = q15.close > q15.vwap or q15.ema9 > q15.ema20
    else:
        candidates = [
            item for item in levels.reaction_levels
            if item.timeframe.upper() in allowed_timeframes and item.value >= price - tolerance
        ]
        level = min(candidates, key=lambda item: item.value, default=None)
        touched = level is not None and (q1.last_high or price) >= level.value - tolerance
        move_away = level is not None and price <= level.value - move_required
        slope_ok = (q1.ema9_slope or 0.0) < 0 and (q2.ema9_slope is None or q2.ema9_slope <= 0)
        rejected = level is not None and price < level.value and q1.close < q1.ema9 and q2.close <= q2.ema9 and slope_ok
        previous_low = _deep_number(previous, "qqq_1m", "last_low")
        structure_confirmed = previous_low is not None and price < previous_low
        session_aligned = -float(context.session_score)
        expected_trend = "BEAR"
        fifteen_ok = q15.close < q15.vwap or q15.ema9 < q15.ema20

    session_floor = float(strategy.get("level_rejection_min_session_score", 15.0))
    trend_ok = (
        decision.primary_trend == expected_trend
        and decision.trend_structure_intact
        and _structure_intact(snapshot, side, strategy)
        and session_aligned >= session_floor
        and fifteen_ok
    )
    score = (
        20.0 * trend_ok
        + 20.0 * touched
        + 20.0 * rejected
        + 20.0 * move_away
        + 20.0 * structure_confirmed
        if level else 0.0
    )
    detail = (
        "No nearby DAILY/WEEKLY/MONTHLY level"
        if level is None
        else (
            f"{level.name} ${level.value:.2f} · {level.timeframe} · tolerance ${tolerance:.2f} · "
            f"move-away {abs(price-level.value)/atr:.2f} ATR · session aligned {session_aligned:+.0f}"
        )
    )
    if level is not None and trend_ok and touched and rejected and move_away and structure_confirmed:
        return _assessment(
            "LEVEL_REJECTION", side, "TRIGGERED", score,
            "Important higher-timeframe level rejected with trend, session and fresh local-structure confirmation",
            trigger=detail,
        )
    if level is not None and trend_ok and touched:
        return _assessment(
            "LEVEL_REJECTION", side, "ARMED", score, detail,
            "Move away from the level, 1m/2m momentum alignment and a fresh local-structure break",
        )
    return _assessment(
        "LEVEL_REJECTION", side, "INACTIVE", score, detail,
        "Only DAILY/WEEKLY/MONTHLY levels aligned with the durable trend and session context qualify",
    )


def _structure_intact(
    snapshot: LiveMarketSnapshot,
    side: str,
    strategy: dict[str, Any] | None = None,
) -> bool:
    structure = snapshot.qqq_5m_structure
    if structure is None or structure.latest_completed_close is None:
        return True
    close = float(structure.latest_completed_close)
    buffer = max(0.01, snapshot.qqq_5m.atr14 * 0.10)
    cfg = strategy or {}
    max_age = max(5.0, float(cfg.get("market_brain_structure_max_age_minutes", 30.0)))
    current = snapshot.collected_at

    if side == "CALL" and structure.latest_higher_low is not None:
        if _pivot_is_fresh(structure.latest_higher_low_at, current, max_age):
            return close > structure.latest_higher_low - buffer
        # An expired swing remains chart context, but it cannot grant entry
        # authority indefinitely. Fall back to current 5m/15m value instead.
        q15 = snapshot.qqq_15m or snapshot.qqq_5m
        fallback = min(float(snapshot.qqq_5m.vwap), float(q15.ema20)) - buffer
        return close > fallback
    if side == "PUT" and structure.latest_lower_high is not None:
        if _pivot_is_fresh(structure.latest_lower_high_at, current, max_age):
            return close < structure.latest_lower_high + buffer
        q15 = snapshot.qqq_15m or snapshot.qqq_5m
        fallback = max(float(snapshot.qqq_5m.vwap), float(q15.ema20)) + buffer
        return close < fallback
    return True


def _pivot_is_fresh(confirmed_at, current, max_age_minutes: float) -> bool:
    if confirmed_at is None:
        return True
    try:
        candidate = confirmed_at
        if candidate.tzinfo is None:
            candidate = candidate.replace(tzinfo=current.tzinfo)
        return max(0.0, (current - candidate).total_seconds()) <= max_age_minutes * 60.0
    except Exception:
        return False


def _deep_number(row: dict[str, Any] | None, *keys: str) -> float | None:
    value: Any = row
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    try:
        parsed = None if value is None else float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _assessment(name: str, side: str, state: str, score: float, reason: str, waiting: str = "", trigger: str = "") -> EntrySetupAssessment:
    return EntrySetupAssessment(
        name=name,
        display_name=SETUP_DISPLAY_NAMES[name],
        side=side,
        state=state,
        score=round(max(0.0, min(100.0, score)), 1),
        reason=reason,
        waiting_for=waiting,
        trigger_detail=trigger,
    )


def _inactive(name: str, reason: str, side: str = "NONE") -> EntrySetupAssessment:
    return _assessment(name, side, "INACTIVE", 0.0, reason)
