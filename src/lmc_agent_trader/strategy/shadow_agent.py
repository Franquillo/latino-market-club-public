from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any

from ..market_clock import as_eastern
from ..models import AgentDecision, DecisionCheck, LiveMarketSnapshot, MarketContextV2, MarketRegimeAssessment
from .regime import classify_market_regime
from .market_brain import MarketBrainAssessment, assess_market_structure
from .extreme_reversal import assess_extreme_bullish_reversal


def evaluate_shadow_snapshot(
    snapshot: LiveMarketSnapshot,
    risk_config: dict[str, Any],
    strategy_config: dict[str, Any],
    *,
    kill_switch_active: bool = False,
    now: datetime | None = None,
    gex_config: dict[str, Any] | None = None,
    brain_state: dict[str, Any] | None = None,
) -> AgentDecision:
    current = now or snapshot.collected_at or datetime.now(timezone.utc)
    current_et = as_eastern(current)
    gex_cfg = gex_config or {}

    if kill_switch_active:
        return AgentDecision(current, "PAUSED", 0.0, "LOCKED", (), ("Emergency kill switch is active",), grade="PAUSED")
    if not snapshot.ready_for_analysis:
        blockers = tuple(check.name for check in snapshot.checks if check.critical and not check.passed)
        return AgentDecision(current, "PAUSED", 0.0, "DATA BLOCKED", (), blockers or ("Critical data validation failed",), grade="PAUSED")
    if snapshot.market_session != "REGULAR":
        return AgentDecision(current, "PAUSED", 0.0, snapshot.market_session, (), (f"Market session is {snapshot.market_session}",), grade="PAUSED")

    entry_start = _parse_hhmm(str(risk_config.get("entry_start_et", "09:45")))
    entry_cutoff = _parse_hhmm(str(risk_config.get("entry_cutoff_et", "15:15")))
    clock = current_et.time().replace(tzinfo=None)
    if clock < entry_start:
        return AgentDecision(current, "WAITING", 0.0, "NO ENTRY YET", (), (f"Entry window opens at {entry_start.strftime('%I:%M %p')} ET",), grade="WAITING")
    if clock > entry_cutoff:
        return AgentDecision(current, "PAUSED", 0.0, "ENTRY WINDOW CLOSED", (), (f"New entries stop at {entry_cutoff.strftime('%I:%M %p')} ET",), grade="PAUSED")

    brain = assess_market_structure(snapshot, brain_state, strategy_config)
    extreme_reversal = assess_extreme_bullish_reversal(snapshot, strategy_config)
    # Persist transparent reversal diagnostics beside the normal market-brain state.
    # The extreme engine does not mutate the durable trend; it only grants a
    # narrowly-scoped CALL authority after capitulation + price confirmation.
    brain.state["extreme_bullish_reversal"] = extreme_reversal.to_state()

    total_markets = max(1, len(snapshot.market_health_snapshots))
    required_health = int(strategy_config.get("minimum_aligned_markets", 3))
    vix_change = None if snapshot.vix_quote is None else snapshot.vix_quote.net_change_percent
    max_vix_calls = float(strategy_config.get("maximum_vix_change_for_calls", 1.0))
    min_vix_puts = float(strategy_config.get("minimum_vix_change_for_puts", 0.5))
    require_spy = bool(strategy_config.get("require_spx_confirmation", True))
    price = snapshot.qqq_quote.price
    vwap_extension = 100.0 * abs(price / snapshot.qqq_1m.vwap - 1.0)
    adx = snapshot.qqq_5m.adx14
    rvol = snapshot.qqq_5m.relative_volume
    atr_expansion = snapshot.qqq_5m.atr_expansion

    bullish_trend_day = _trend_day(snapshot, "CALL")
    bearish_trend_day = _trend_day(snapshot, "PUT")

    q2 = snapshot.qqq_2m or snapshot.qqq_1m
    call_direction_count = sum((
        price > snapshot.qqq_1m.vwap and snapshot.qqq_1m.ema9 > snapshot.qqq_1m.ema20,
        q2.close > q2.vwap and q2.ema9 > q2.ema20,
        snapshot.qqq_5m.close > snapshot.qqq_5m.vwap and snapshot.qqq_5m.ema9 > snapshot.qqq_5m.ema20,
    ))
    put_direction_count = sum((
        price < snapshot.qqq_1m.vwap and snapshot.qqq_1m.ema9 < snapshot.qqq_1m.ema20,
        q2.close < q2.vwap and q2.ema9 < q2.ema20,
        snapshot.qqq_5m.close < snapshot.qqq_5m.vwap and snapshot.qqq_5m.ema9 < snapshot.qqq_5m.ema20,
    ))
    context_execution = 0.0 if snapshot.context_v2 is None else snapshot.context_v2.execution_score
    normal_call_direction = brain.primary_trend == "BULL" and brain.structure_intact
    call_direction_ok = normal_call_direction or extreme_reversal.authorized
    # Once a verified capitulation extreme is active, do not keep chasing fresh
    # PUT entries into the statistically stretched low. The bot must wait for
    # either reversal confirmation or the extreme condition to clear.
    put_direction_ok = brain.primary_trend == "BEAR" and brain.structure_intact and not extreme_reversal.active
    call_direction_detail = (
        f"Extreme bullish reversal authority {extreme_reversal.phase}; score {extreme_reversal.score:.0f}/100"
        if extreme_reversal.authorized
        else f"{brain.display_bias}; confidence {brain.confidence:.0f}; execution {call_direction_count}/3; invalidation {brain.invalidation_level}"
    )

    call_checks: list[DecisionCheck] = [
        _hard("Market structure brain supports calls", call_direction_ok, "Direction", call_direction_detail, 12),
        _context_authority_check(snapshot, "CALL", strategy_config, 12, extreme_reversal_override=extreme_reversal.authorized),
        _soft_boolean("QQQ above 1m VWAP", price > snapshot.qqq_1m.vwap, "Trend", f"QQQ ${price:.2f} vs VWAP ${snapshot.qqq_1m.vwap:.2f}", 5),
        _soft_boolean("QQQ 1m EMA trend bullish", snapshot.qqq_1m.ema9 > snapshot.qqq_1m.ema20, "Trend", f"EMA9 {snapshot.qqq_1m.ema9:.2f} vs EMA20 {snapshot.qqq_1m.ema20:.2f}", 5),
        _soft_boolean("QQQ 2m trend bullish", q2.bullish, "Trend", f"2m close {q2.close:.2f}; EMA9 {q2.ema9:.2f} vs EMA20 {q2.ema20:.2f}", 7),
        _soft_boolean("QQQ 5m above VWAP", snapshot.qqq_5m.close > snapshot.qqq_5m.vwap, "Trend", f"5m close {snapshot.qqq_5m.close:.2f} vs VWAP {snapshot.qqq_5m.vwap:.2f}", 9),
        _soft_boolean("QQQ 5m EMA trend bullish", snapshot.qqq_5m.ema9 > snapshot.qqq_5m.ema20, "Trend", f"EMA9 {snapshot.qqq_5m.ema9:.2f} vs EMA20 {snapshot.qqq_5m.ema20:.2f}", 9),
        _soft_boolean("SPY confirms bullish direction", snapshot.spy_5m.bullish if require_spy else True, "Market", "SPY 5m bullish" if snapshot.spy_5m.bullish else "SPY 5m not bullish", 6),
        _soft_ratio(f"Market health bullish {required_health}/{total_markets}", min(1.0, snapshot.bullish_market_count / max(1, required_health)), "Market", f"{snapshot.bullish_market_count}/{total_markets} markets bullish", 7),
        _structure_soft_check(snapshot, "CALL", 7),
        _hard("Nearest valid call or one-strike ITM fallback passes safety checks", snapshot.call_candidate is not None, "Contract", _candidate_detail(snapshot.call_candidate, "call") if snapshot.call_candidate else "Nearest and one-strike deeper ITM call both failed freshness/spread/volume/delta/premium/DTE", 12),
        _extension_check(vwap_extension, bullish_trend_day, "CALL", strategy_config, 5),
        _vix_check(vix_change, "CALL", max_vix_calls, min_vix_puts, 3),
        _soft_ratio("5m trend strength (ADX)", _adx_ratio(adx), "Momentum", "ADX unavailable" if adx is None else f"ADX {adx:.1f}", 4),
        _soft_ratio("5m relative volume", _rvol_ratio(rvol), "Momentum", "RVOL unavailable" if rvol is None else f"RVOL {rvol:.2f}", 3),
        _soft_ratio("ATR is supporting expansion", _atr_ratio(atr_expansion), "Momentum", "ATR expansion unavailable" if atr_expansion is None else f"ATR expansion {atr_expansion:.2f}x", 2),
        _time_quality_check(clock, 2),
    ]
    put_checks: list[DecisionCheck] = [
        _hard(
            "Market structure brain supports puts",
            put_direction_ok,
            "Direction",
            (
                f"Bullish capitulation watch {extreme_reversal.phase} blocks fresh PUT chasing; score {extreme_reversal.score:.0f}/100"
                if extreme_reversal.active
                else f"{brain.display_bias}; confidence {brain.confidence:.0f}; execution {put_direction_count}/3; invalidation {brain.invalidation_level}"
            ),
            12,
        ),
        _context_authority_check(snapshot, "PUT", strategy_config, 12),
        _soft_boolean("QQQ below 1m VWAP", price < snapshot.qqq_1m.vwap, "Trend", f"QQQ ${price:.2f} vs VWAP ${snapshot.qqq_1m.vwap:.2f}", 5),
        _soft_boolean("QQQ 1m EMA trend bearish", snapshot.qqq_1m.ema9 < snapshot.qqq_1m.ema20, "Trend", f"EMA9 {snapshot.qqq_1m.ema9:.2f} vs EMA20 {snapshot.qqq_1m.ema20:.2f}", 5),
        _soft_boolean("QQQ 2m trend bearish", q2.bearish, "Trend", f"2m close {q2.close:.2f}; EMA9 {q2.ema9:.2f} vs EMA20 {q2.ema20:.2f}", 7),
        _soft_boolean("QQQ 5m below VWAP", snapshot.qqq_5m.close < snapshot.qqq_5m.vwap, "Trend", f"5m close {snapshot.qqq_5m.close:.2f} vs VWAP {snapshot.qqq_5m.vwap:.2f}", 9),
        _soft_boolean("QQQ 5m EMA trend bearish", snapshot.qqq_5m.ema9 < snapshot.qqq_5m.ema20, "Trend", f"EMA9 {snapshot.qqq_5m.ema9:.2f} vs EMA20 {snapshot.qqq_5m.ema20:.2f}", 9),
        _soft_boolean("SPY confirms bearish direction", snapshot.spy_5m.bearish if require_spy else True, "Market", "SPY 5m bearish" if snapshot.spy_5m.bearish else "SPY 5m not bearish", 6),
        _soft_ratio(f"Market health bearish {required_health}/{total_markets}", min(1.0, snapshot.bearish_market_count / max(1, required_health)), "Market", f"{snapshot.bearish_market_count}/{total_markets} markets bearish", 7),
        _structure_soft_check(snapshot, "PUT", 7),
        _hard("Nearest valid put or one-strike ITM fallback passes safety checks", snapshot.put_candidate is not None, "Contract", _candidate_detail(snapshot.put_candidate, "put") if snapshot.put_candidate else "Nearest and one-strike deeper ITM put both failed freshness/spread/volume/delta/premium/DTE", 12),
        _extension_check(vwap_extension, bearish_trend_day, "PUT", strategy_config, 5),
        _vix_check(vix_change, "PUT", max_vix_calls, min_vix_puts, 3),
        _soft_ratio("5m trend strength (ADX)", _adx_ratio(adx), "Momentum", "ADX unavailable" if adx is None else f"ADX {adx:.1f}", 4),
        _soft_ratio("5m relative volume", _rvol_ratio(rvol), "Momentum", "RVOL unavailable" if rvol is None else f"RVOL {rvol:.2f}", 3),
        _soft_ratio("ATR is supporting expansion", _atr_ratio(atr_expansion), "Momentum", "ATR expansion unavailable" if atr_expansion is None else f"ATR expansion {atr_expansion:.2f}x", 2),
        _time_quality_check(clock, 2),
    ]
    if extreme_reversal.active:
        call_checks.append(_soft_ratio(
            "Extreme bullish reversal evidence",
            extreme_reversal.score / 100.0,
            "Reversal",
            f"{extreme_reversal.phase} · " + "; ".join(extreme_reversal.reasons[:4]),
            18,
        ))
        put_checks.append(_hard(
            "No active bullish capitulation watch",
            False,
            "Reversal",
            f"{extreme_reversal.phase} · extreme low must resolve before a fresh PUT",
            8,
        ))

    _append_context_v2_checks(snapshot, call_checks, put_checks)

    _append_gex_checks(snapshot, call_checks, put_checks, gex_cfg)
    regime = classify_market_regime(snapshot, strategy_config, now=current)

    call_score = _weighted_score(call_checks)
    put_score = _weighted_score(put_checks)
    call_hard_pass = all(check.passed for check in call_checks if check.required)
    put_hard_pass = all(check.passed for check in put_checks if check.required)
    entry_score = float(strategy_config.get("minimum_entry_score", 72.0))
    strong_score = float(strategy_config.get("strong_entry_score", 85.0))
    watch_score = float(strategy_config.get("watch_score", 55.0))

    brain_minimum_score = float(strategy_config.get("market_brain_minimum_entry_score", watch_score))
    range_entry_floor = float(strategy_config.get("range_directional_entry_floor", 90.0))
    range_confidence_cap = float(strategy_config.get("range_directional_confidence_cap", 79.0))
    directional_entry_floor = max(
        brain_minimum_score,
        range_entry_floor if regime.name == "RANGE" else brain_minimum_score,
    )
    call_brain_ready = brain.entry_ready and brain.entry_side == "CALL"
    put_brain_ready = brain.entry_ready and brain.entry_side == "PUT"

    extreme_authority_floor = float(strategy_config.get("extreme_reversal_authority_score", 85.0))
    if extreme_reversal.authorized and call_hard_pass and extreme_reversal.score >= extreme_authority_floor:
        candidate = snapshot.call_candidate
        return _decision(
            current, "CALL SETUP", extreme_reversal.score, "EXTREME BULLISH REVERSAL",
            call_checks, put_checks, None if candidate is None else candidate.symbol,
            call_score, put_score, "REVERSAL CALL", regime, snapshot.context_v2,
            brain=brain, preferred_side="CALL",
        )

    if call_hard_pass and call_brain_ready and call_score >= directional_entry_floor:
        candidate = snapshot.call_candidate
        grade = "CALL" if regime.name == "RANGE" else "STRONG CALL" if call_score >= strong_score else "CALL"
        reported_confidence = min(call_score, range_confidence_cap) if regime.name == "RANGE" else call_score
        return _decision(
            current, "CALL SETUP", reported_confidence, brain.display_bias,
            call_checks, put_checks, None if candidate is None else candidate.symbol,
            call_score, put_score, grade, regime, snapshot.context_v2,
            brain=brain, preferred_side="CALL",
        )
    if put_hard_pass and put_brain_ready and put_score >= directional_entry_floor:
        candidate = snapshot.put_candidate
        grade = "PUT" if regime.name == "RANGE" else "STRONG PUT" if put_score >= strong_score else "PUT"
        reported_confidence = min(put_score, range_confidence_cap) if regime.name == "RANGE" else put_score
        return _decision(
            current, "PUT SETUP", reported_confidence, brain.display_bias,
            call_checks, put_checks, None if candidate is None else candidate.symbol,
            call_score, put_score, grade, regime, snapshot.context_v2,
            brain=brain, preferred_side="PUT",
        )

    # The durable chart state owns the bias. A short-term pullback may lower the
    # weighted score, but it cannot relabel an intact bull trend as bearish (or
    # vice versa). The bot waits for resumption instead of fighting the trend.
    preferred_side = "CALL" if brain.primary_trend == "BULL" else "PUT" if brain.primary_trend == "BEAR" else ("CALL" if call_score >= put_score else "PUT")
    leading_score = call_score if preferred_side == "CALL" else put_score
    hard_pass = call_hard_pass if preferred_side == "CALL" else put_hard_pass
    grade = "WATCH" if hard_pass and leading_score >= watch_score else "HOLD"
    return _decision(
        current, "HOLD", leading_score, brain.display_bias,
        call_checks, put_checks, None, call_score, put_score, grade,
        regime, snapshot.context_v2, brain=brain, preferred_side=preferred_side,
    )


def _candidate_detail(candidate, side: str) -> str:
    if candidate is None:
        return f"No valid {side} contract"
    selection = candidate.reasons[0] if candidate.reasons else "validated contract"
    return f"${candidate.strike:.0f} {side} selected · {selection} · OI informational only"


def _append_gex_checks(snapshot: LiveMarketSnapshot, calls: list[DecisionCheck], puts: list[DecisionCheck], config: dict[str, Any]) -> None:
    """Add GEX as context only. It can change score and execution expectations,
    but never veto observable price structure or a valid entry trigger.
    """
    if not bool(config.get("enabled", False)):
        return
    gex = snapshot.gex
    if gex is None:
        calls.append(_soft_ratio("GEX proxy context", 0.40, "GEX", "Unavailable; price action remains authoritative", 4))
        puts.append(_soft_ratio("GEX proxy context", 0.40, "GEX", "Unavailable; price action remains authoritative", 4))
        return

    price = snapshot.qqq_quote.price
    atr = max(snapshot.qqq_5m.atr14, 0.01)
    min_room_atr = float(config.get("minimum_room_to_wall_atr", 0.35))
    confidence_ratio = max(0.15, min(1.0, gex.confidence_score / 100.0))
    calls.append(_soft_ratio("GEX model confidence", confidence_ratio, "GEX", f"{gex.confidence_label} · {gex.confidence_score:.0f}/100 · context only", 2))
    puts.append(_soft_ratio("GEX model confidence", confidence_ratio, "GEX", f"{gex.confidence_label} · {gex.confidence_score:.0f}/100 · context only", 2))

    call_room = None if gex.call_wall is None else (gex.call_wall - price) / atr
    put_room = None if gex.put_wall is None else (price - gex.put_wall) / atr
    call_ratio = _wall_context_ratio(call_room, min_room_atr, price >= (gex.call_wall or float('inf')), snapshot.qqq_5m.close >= (gex.call_wall or float('inf')))
    put_ratio = _wall_context_ratio(put_room, min_room_atr, price <= (gex.put_wall or float('-inf')), snapshot.qqq_5m.close <= (gex.put_wall or float('-inf')))
    call_detail = "Call wall unavailable" if call_room is None else f"Call wall ${gex.call_wall:.2f}; room {call_room:+.2f} ATR; reaction/target context"
    put_detail = "Put wall unavailable" if put_room is None else f"Put wall ${gex.put_wall:.2f}; room {put_room:+.2f} ATR; reaction/target context"
    calls.append(_soft_ratio("Room to call wall / breakout context", call_ratio, "GEX", call_detail, 5))
    puts.append(_soft_ratio("Room to put wall / breakdown context", put_ratio, "GEX", put_detail, 5))

    zero = gex.modeled_zero_gamma
    if zero is None:
        calls.append(_soft_ratio("Zero-gamma context", 0.55, "GEX", f"Unavailable; regime {gex.regime}", 3))
        puts.append(_soft_ratio("Zero-gamma context", 0.55, "GEX", f"Unavailable; regime {gex.regime}", 3))
    else:
        distance_atr = (price - zero) / atr
        call_ratio = 1.0 if distance_atr >= 0.35 else 0.70 if distance_atr >= -0.35 else 0.35
        put_ratio = 1.0 if distance_atr <= -0.35 else 0.70 if distance_atr <= 0.35 else 0.35
        detail = f"QQQ ${price:.2f} vs modeled zero gamma ${zero:.2f} ({distance_atr:+.2f} ATR)"
        calls.append(_soft_ratio("Zero-gamma context", call_ratio, "GEX", detail, 3))
        puts.append(_soft_ratio("Zero-gamma context", put_ratio, "GEX", detail, 3))


def _wall_context_ratio(room_atr: float | None, minimum: float, beyond_wall: bool, confirmed: bool) -> float:
    if room_atr is None:
        return 0.50
    if beyond_wall:
        return 1.0 if confirmed else 0.65
    if room_atr >= max(1.0, minimum * 2.0):
        return 1.0
    if room_atr >= minimum:
        return 0.75
    if room_atr >= 0:
        return 0.35
    return 0.50



def _context_authority_check(
    snapshot: LiveMarketSnapshot,
    side: str,
    config: dict[str, Any],
    weight: float,
    *,
    extreme_reversal_override: bool = False,
) -> DecisionCheck:
    """Protect session direction without letting distant HTF trend veto a real trend day.

    The 1h/30m/15m session group remains a hard direction gate. Monthly/weekly/
    daily/4h context may normally block a countertrend entry, but once both the
    session group and the 5m/2m/1m execution group are strongly aligned, the
    higher-timeframe opposition becomes a caution/score penalty instead of an
    absolute veto. This keeps a 1m wiggle from overriding context while allowing
    a confirmed 0DTE intraday reversal or trend day to trade.
    """
    if side == "CALL" and extreme_reversal_override:
        return _hard(
            "Session / higher-timeframe authority",
            True,
            "Direction",
            "Validated Extreme Bullish Reversal overrides the stale bearish session gate only after capitulation and 1m/2m price confirmation",
            weight,
        )
    context = snapshot.context_v2
    if context is None:
        # Legacy/synthetic snapshots may not carry context v2. Live collection
        # normally does; the market-structure hard rule remains active here.
        return _hard(
            "Session / higher-timeframe authority",
            True,
            "Direction",
            "Context v2 unavailable; durable 15m/5m structure rule remains authoritative",
            weight,
        )

    sign = 1.0 if side == "CALL" else -1.0
    session_aligned = sign * float(context.session_score)
    higher_aligned = sign * float(context.higher_timeframe_score)
    execution_aligned = sign * float(context.execution_score)
    session_floor = float(config.get("session_context_entry_floor", 5.0))
    higher_floor = float(config.get("higher_timeframe_countertrend_floor", -45.0))
    override_session_floor = float(config.get("higher_timeframe_override_session_score", 25.0))
    override_execution_floor = float(config.get("higher_timeframe_override_execution_score", 25.0))

    session_ok = session_aligned >= session_floor
    intraday_override = (
        session_aligned >= override_session_floor
        and execution_aligned >= override_execution_floor
    )
    higher_ok = higher_aligned >= higher_floor or intraday_override
    passed = session_ok and higher_ok
    detail = (
        f"{side} aligned session {session_aligned:+.1f} (1h/30m/15m; floor {session_floor:+.1f}); "
        f"higher {higher_aligned:+.1f} (monthly/weekly/daily/4h; floor {higher_floor:+.1f}); "
        f"execution {execution_aligned:+.1f} (5m/2m/1m); "
        f"intraday override requires session {override_session_floor:+.1f} + execution {override_execution_floor:+.1f}"
    )
    return _hard("Session / higher-timeframe authority", passed, "Direction", detail, weight)

def _append_context_v2_checks(snapshot: LiveMarketSnapshot, calls: list[DecisionCheck], puts: list[DecisionCheck]) -> None:
    context = snapshot.context_v2
    if context is None:
        calls.append(_soft_ratio("Higher-timeframe context", 0.50, "Context", "Context v2 unavailable", 8))
        puts.append(_soft_ratio("Higher-timeframe context", 0.50, "Context", "Context v2 unavailable", 8))
        return
    calls.extend([
        _soft_ratio("Higher-timeframe context", _signed_context_ratio(context.higher_timeframe_score, "CALL"), "Context", f"Monthly/weekly/daily/4h {context.higher_timeframe_score:+.0f} · {context.trade_style}", 8),
        _soft_ratio("Session context", _signed_context_ratio(context.session_score, "CALL"), "Session", f"1h/30m/15m {context.session_score:+.0f} · {context.alignment_label}", 10),
        _soft_ratio("Execution-timeframe context", _signed_context_ratio(context.execution_score, "CALL"), "Execution", f"5m/2m/1m {context.execution_score:+.0f}", 9),
        _location_context_check(snapshot, "CALL", 7),
        _squeeze_context_check(snapshot, "CALL", 6),
    ])
    puts.extend([
        _soft_ratio("Higher-timeframe context", _signed_context_ratio(context.higher_timeframe_score, "PUT"), "Context", f"Monthly/weekly/daily/4h {context.higher_timeframe_score:+.0f} · {context.trade_style}", 8),
        _soft_ratio("Session context", _signed_context_ratio(context.session_score, "PUT"), "Session", f"1h/30m/15m {context.session_score:+.0f} · {context.alignment_label}", 10),
        _soft_ratio("Execution-timeframe context", _signed_context_ratio(context.execution_score, "PUT"), "Execution", f"5m/2m/1m {context.execution_score:+.0f}", 9),
        _location_context_check(snapshot, "PUT", 7),
        _squeeze_context_check(snapshot, "PUT", 6),
    ])


def _signed_context_ratio(score: float, side: str) -> float:
    aligned = score if side == "CALL" else -score
    return max(0.0, min(1.0, (aligned + 100.0) / 200.0))


def _location_context_check(snapshot: LiveMarketSnapshot, side: str, weight: float) -> DecisionCheck:
    context = snapshot.context_v2
    levels = None if context is None else context.levels
    if levels is None:
        return _soft_ratio("Room to next key price level", 0.50, "Location", "Reference levels unavailable", weight)
    level = levels.nearest_resistance if side == "CALL" else levels.nearest_support
    if level is None or level.distance_atr is None:
        return _soft_ratio("Room to next key price level", 0.65, "Location", "No nearby opposing level detected", weight)
    distance = level.distance_atr
    ratio = 1.0 if distance >= 1.0 else 0.75 if distance >= 0.50 else 0.40 if distance >= 0.20 else 0.15
    detail = f"{level.name} ${level.value:.2f} · {distance:.2f} ATR away · {level.timeframe}"
    return _soft_ratio("Room to next key price level", ratio, "Location", detail, weight)


def _squeeze_context_check(snapshot: LiveMarketSnapshot, side: str, weight: float) -> DecisionCheck:
    context = snapshot.context_v2
    if context is None:
        return _soft_ratio("Compression / expansion context", 0.50, "Volatility", "Context unavailable", weight)
    sign = 1 if side == "CALL" else -1
    fired = [item for item in context.timeframes if item.squeeze_state.startswith("FIRED")]
    aligned_fired = [item for item in fired if (item.momentum or 0.0) * sign > 0]
    opposite_fired = [item for item in fired if (item.momentum or 0.0) * sign < 0]
    if aligned_fired:
        ratio = 1.0
        detail = "Aligned squeeze release: " + ", ".join(item.timeframe for item in aligned_fired)
    elif opposite_fired:
        ratio = 0.15
        detail = "Opposing squeeze release: " + ", ".join(item.timeframe for item in opposite_fired)
    elif context.compression_timeframes:
        ratio = 0.45
        detail = "Compression active: " + ", ".join(context.compression_timeframes)
    elif context.expansion_timeframes:
        ratio = 0.80
        detail = "Volatility expansion: " + ", ".join(context.expansion_timeframes)
    else:
        ratio = 0.65
        detail = "No major squeeze signal"
    return _soft_ratio("Compression / expansion context", ratio, "Volatility", detail, weight)


def _structure_soft_check(snapshot: LiveMarketSnapshot, side: str, weight: float) -> DecisionCheck:
    hard_version = _structure_check(snapshot, side, weight)
    return _soft_ratio(hard_version.name, 1.0 if hard_version.passed else 0.20, hard_version.category, hard_version.detail, weight)


def _soft_boolean(name: str, passed: bool, category: str, detail: str, weight: float) -> DecisionCheck:
    return _soft_ratio(name, 1.0 if passed else 0.0, category, detail, weight)


def _structure_check(snapshot: LiveMarketSnapshot, side: str, weight: float) -> DecisionCheck:
    structure = snapshot.qqq_5m_structure
    if structure is None or structure.latest_completed_close is None:
        return _hard("5m structure is not broken", True, "Structure", "Structure confirmation not yet available; no completed break detected", weight)
    buffer = max(0.01, snapshot.qqq_5m.atr14 * 0.10)
    close = float(structure.latest_completed_close)
    if side == "CALL":
        reference = structure.latest_higher_low
        if reference is None:
            return _hard("5m bullish structure is intact", True, "Structure", "No confirmed higher low yet; no structure break", weight)
        exit_level = reference - buffer
        return _hard("5m bullish structure is intact", close > exit_level, "Structure", f"Completed close ${close:.2f} vs higher-low exit ${exit_level:.2f}", weight)
    reference = structure.latest_lower_high
    if reference is None:
        return _hard("5m bearish structure is intact", True, "Structure", "No confirmed lower high yet; no structure break", weight)
    exit_level = reference + buffer
    return _hard("5m bearish structure is intact", close < exit_level, "Structure", f"Completed close ${close:.2f} vs lower-high exit ${exit_level:.2f}", weight)


def _extension_check(extension: float, trend_day: bool, side: str, config: dict[str, Any], weight: float) -> DecisionCheck:
    normal_full = float(config.get("normal_extension_full_score_percent", 0.35))
    normal_partial = float(config.get("normal_extension_partial_score_percent", 0.75))
    normal_max = float(config.get("normal_extension_max_score_percent", 1.00))
    trend_full = float(config.get("trend_day_extension_full_score_percent", 0.75))
    trend_partial = float(config.get("trend_day_extension_partial_score_percent", 1.00))
    trend_max = float(config.get("trend_day_extension_max_score_percent", 1.50))
    full, partial, maximum = (trend_full, trend_partial, trend_max) if trend_day else (normal_full, normal_partial, normal_max)
    if extension <= full:
        ratio = 1.0
    elif extension <= partial:
        ratio = 0.70
    elif extension <= maximum:
        ratio = 0.35
    else:
        ratio = 0.0
    regime = "trend-day allowance" if trend_day else "normal allowance"
    return _soft_ratio("VWAP extension / chase risk", ratio, "Risk", f"{side} extension {extension:.2f}% · {regime} max {maximum:.2f}%", weight)


def _vix_check(vix_change: float | None, side: str, max_calls: float, min_puts: float, weight: float) -> DecisionCheck:
    if vix_change is None:
        return _soft_ratio("VIX confirmation", 0.50, "Market", "VIX change unavailable", weight)
    if side == "CALL":
        ratio = 1.0 if vix_change <= max_calls else 0.65 if vix_change <= max_calls + 2.0 else 0.25 if vix_change <= max_calls + 4.0 else 0.0
        detail = f"VIX {vix_change:+.2f}% · full call score ≤ {max_calls:+.2f}%"
    else:
        ratio = 1.0 if vix_change >= min_puts else 0.65 if vix_change >= min_puts - 1.0 else 0.25 if vix_change >= min_puts - 3.0 else 0.0
        detail = f"VIX {vix_change:+.2f}% · full put score ≥ {min_puts:+.2f}%"
    return _soft_ratio("VIX confirmation", ratio, "Market", detail, weight)


def _trend_day(snapshot: LiveMarketSnapshot, side: str) -> bool:
    adx = snapshot.qqq_5m.adx14 or 0.0
    atr_expansion = snapshot.qqq_5m.atr_expansion or 0.0
    if side == "CALL":
        aligned = snapshot.qqq_5m.bullish and snapshot.bullish_market_count == len(snapshot.market_health_snapshots)
    else:
        aligned = snapshot.qqq_5m.bearish and snapshot.bearish_market_count == len(snapshot.market_health_snapshots)
    return aligned and adx >= 23.0 and atr_expansion >= 0.85


def _adx_ratio(value: float | None) -> float:
    if value is None:
        return 0.50
    return 1.0 if value >= 25 else 0.65 if value >= 20 else 0.25


def _rvol_ratio(value: float | None) -> float:
    if value is None:
        return 0.50
    return 1.0 if value >= 1.0 else 0.65 if value >= 0.70 else 0.25


def _atr_ratio(value: float | None) -> float:
    if value is None:
        return 0.50
    return 1.0 if value >= 1.0 else 0.65 if value >= 0.85 else 0.25


def _time_quality_check(clock: time, weight: float) -> DecisionCheck:
    if time(9, 45) <= clock < time(11, 30):
        ratio, detail = 1.0, "Opening/morning momentum window"
    elif time(11, 30) <= clock < time(13, 30):
        ratio, detail = 0.60, "Midday window"
    else:
        ratio, detail = 0.85, "Afternoon momentum window"
    return _soft_ratio("Time-of-day quality", ratio, "Timing", detail, weight)


def _hard(name: str, passed: bool, category: str, detail: str, weight: float) -> DecisionCheck:
    return DecisionCheck(name=name, passed=bool(passed), required=True, category=category, detail=detail, weight=weight, points=weight if passed else 0.0, status="PASS" if passed else "BLOCK")


def _soft_ratio(name: str, ratio: float, category: str, detail: str, weight: float) -> DecisionCheck:
    ratio = max(0.0, min(1.0, ratio))
    status = "PASS" if ratio >= 0.80 else "CAUTION" if ratio > 0 else "PENALTY"
    return DecisionCheck(name=name, passed=ratio >= 0.80, required=False, category=category, detail=detail, weight=weight, points=round(weight * ratio, 2), status=status)


def _weighted_score(checks: list[DecisionCheck]) -> float:
    total = sum(max(0.0, check.weight) for check in checks)
    return 0.0 if total <= 0 else round(100.0 * sum(max(0.0, check.points) for check in checks) / total, 1)


def _decision(
    current: datetime,
    action: str,
    confidence: float,
    bias: str,
    call_checks: list[DecisionCheck],
    put_checks: list[DecisionCheck],
    selected_contract: str | None,
    call_score: float,
    put_score: float,
    grade: str,
    regime: MarketRegimeAssessment | None = None,
    context: MarketContextV2 | None = None,
    *,
    brain: MarketBrainAssessment | None = None,
    preferred_side: str | None = None,
) -> AgentDecision:
    selected_side = preferred_side or ("CALL" if call_score >= put_score else "PUT")
    leading = call_checks if selected_side == "CALL" else put_checks
    reasons = tuple(check.name for check in leading if (check.required and check.passed) or (not check.required and check.points > 0))
    hard_failures = tuple(check.name for check in leading if check.required and not check.passed)
    blockers = hard_failures
    hard_pass = not hard_failures
    side_checks = call_checks if selected_side == "CALL" else put_checks
    category_scores = _category_scores(side_checks)
    return AgentDecision(
        timestamp=current,
        action=action,
        confidence=round(confidence, 1),
        bias=bias,
        reasons=reasons,
        blockers=blockers,
        selected_contract=selected_contract,
        call_alignment=round(call_score, 1),
        put_alignment=round(put_score, 1),
        call_checks=tuple(call_checks),
        put_checks=tuple(put_checks),
        grade=grade,
        hard_rules_passed=hard_pass,
        hard_failures=hard_failures,
        regime_name="UNCLASSIFIED" if regime is None else regime.name,
        regime_confidence=0.0 if regime is None else regime.confidence,
        context_score=category_scores.get("Context", 50.0),
        session_score=category_scores.get("Session", 50.0),
        trend_score=category_scores.get("Trend", 50.0),
        setup_score=0.0,
        trigger_score=0.0,
        execution_score=category_scores.get("Execution", category_scores.get("Contract", 50.0)),
        location_score=category_scores.get("Location", 50.0),
        gex_context_score=category_scores.get("GEX", 50.0),
        trade_style="NEUTRAL" if context is None else context.trade_style,
        primary_trend="RANGE" if brain is None else brain.primary_trend,
        market_phase="RANGE" if brain is None else brain.phase,
        trend_confidence=0.0 if brain is None else brain.confidence,
        trend_structure_intact=False if brain is None else brain.structure_intact,
        trend_invalidation_level=None if brain is None else brain.invalidation_level,
        trend_entry_side="NONE" if brain is None else brain.entry_side,
        trend_entry_ready=False if brain is None else brain.entry_ready,
        trend_waiting_for="" if brain is None else brain.waiting_for,
        trend_reasons=() if brain is None else brain.reasons,
        market_brain_state={} if brain is None else brain.state,
    )


def _category_scores(checks: list[DecisionCheck]) -> dict[str, float]:
    output: dict[str, float] = {}
    categories = {check.category for check in checks}
    for category in categories:
        group = [check for check in checks if check.category == category]
        total = sum(max(0.0, check.weight) for check in group)
        output[category] = 50.0 if total <= 0 else round(100.0 * sum(max(0.0, check.points) for check in group) / total, 1)
    return output


def _parse_hhmm(value: str) -> time:
    hour, minute = (int(part) for part in value.split(":", maxsplit=1))
    return time(hour=hour, minute=minute)
