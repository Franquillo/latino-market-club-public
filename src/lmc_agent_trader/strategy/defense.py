from __future__ import annotations

import math
from typing import Any, Iterable

from ..models import DefenseAssessment, LiveMarketSnapshot, PaperTrade


def evaluate_trade_defense(
    trade: PaperTrade,
    snapshot: LiveMarketSnapshot,
    history: Iterable[dict[str, Any]] = (),
    *,
    config: dict[str, Any] | None = None,
    current_option_bid: float | None = None,
) -> DefenseAssessment:
    """Score evidence that the active QQQ move is deteriorating.

    The score is intentionally asymmetric: 1m signals warn, 2m signals confirm
    deterioration, and 5m signals carry the most weight. The engine only tightens
    protection; it never loosens an existing stop.
    """
    cfg = config or {}
    if not bool(cfg.get("defense_engine_enabled", False)):
        return DefenseAssessment(0.0, "DISABLED", "Normal stop management", ())

    side = trade.side.upper()
    q1 = snapshot.qqq_1m
    q2 = snapshot.qqq_2m or q1
    q5 = snapshot.qqq_5m
    previous = next(iter(history), None)
    signals: list[tuple[str, float]] = []

    def add(condition: bool, label: str, weight: float) -> None:
        if condition:
            signals.append((label, weight))

    price = snapshot.qqq_quote.price
    previous_rsi1 = _deep_number(previous, "qqq_1m", "rsi14")
    previous_rsi2 = _deep_number(previous, "qqq_2m", "rsi14")
    previous_rsi5 = _deep_number(previous, "qqq_5m", "rsi14")
    rsi1 = q1.rsi14 if q1.rsi14 is not None else 50.0
    rsi2 = q2.rsi14 if q2.rsi14 is not None else 50.0
    rsi5 = q5.rsi14 if q5.rsi14 is not None else 50.0

    if side == "CALL":
        add(price < q1.ema9, "1m price lost EMA9", 8)
        add(q1.ema9 < q1.ema20, "1m EMA9 crossed below EMA20", 10)
        add((q1.ema9_slope or 0.0) < 0, "1m EMA9 slope turned down", 5)
        add(previous_rsi1 is not None and rsi1 < previous_rsi1 - 4 and rsi1 < 55, "1m RSI rolled over", 5)
        add(q2.close < q2.ema9, "2m close lost EMA9", 12)
        add(q2.ema9 < q2.ema20, "2m EMA9 crossed below EMA20", 15)
        add((q2.ema9_slope or 0.0) < 0, "2m EMA9 slope turned down", 7)
        add(previous_rsi2 is not None and rsi2 < previous_rsi2 - 4 and rsi2 < 50, "2m RSI confirms weakening", 8)
        add(q5.close < q5.ema9, "5m close lost EMA9", 15)
        add(q5.ema9 < q5.ema20, "5m EMA9 crossed below EMA20", 25)
        add((q5.ema9_slope or 0.0) < 0, "5m EMA9 slope turned down", 10)
        add(previous_rsi5 is not None and rsi5 < previous_rsi5 - 3 and rsi5 < 48, "5m RSI confirms trend loss", 10)
        add(_has_lower_high(snapshot.qqq_1m_structure, since=trade.opened_at), "1m lower high confirmed after entry", 8)
        add(_has_lower_high(snapshot.qqq_2m_structure, since=trade.opened_at), "2m lower high confirmed after entry", 12)
        add(_five_minute_structure_broken(snapshot, side), "5m bullish structure broke", 40)
        required = int(cfg.get("minimum_aligned_markets", 3))
        add(snapshot.bullish_market_count < required, "Broader market stopped confirming calls", 8)
        add(bool(snapshot.vix_quote and (snapshot.vix_quote.net_change_percent or 0.0) >= float(cfg.get("defense_vix_against_threshold_percent", 2.0))), "VIX accelerated against the call", 8)
        add(_wall_rejection(snapshot, side), "QQQ is rejecting near the call wall", 6)
    else:
        add(price > q1.ema9, "1m price reclaimed EMA9 against the put", 8)
        add(q1.ema9 > q1.ema20, "1m EMA9 crossed above EMA20", 10)
        add((q1.ema9_slope or 0.0) > 0, "1m EMA9 slope turned up", 5)
        add(previous_rsi1 is not None and rsi1 > previous_rsi1 + 4 and rsi1 > 45, "1m RSI rolled up against the put", 5)
        add(q2.close > q2.ema9, "2m close reclaimed EMA9", 12)
        add(q2.ema9 > q2.ema20, "2m EMA9 crossed above EMA20", 15)
        add((q2.ema9_slope or 0.0) > 0, "2m EMA9 slope turned up", 7)
        add(previous_rsi2 is not None and rsi2 > previous_rsi2 + 4 and rsi2 > 50, "2m RSI confirms reversal", 8)
        add(q5.close > q5.ema9, "5m close reclaimed EMA9", 15)
        add(q5.ema9 > q5.ema20, "5m EMA9 crossed above EMA20", 25)
        add((q5.ema9_slope or 0.0) > 0, "5m EMA9 slope turned up", 10)
        add(previous_rsi5 is not None and rsi5 > previous_rsi5 + 3 and rsi5 > 52, "5m RSI confirms trend loss", 10)
        add(_has_higher_low(snapshot.qqq_1m_structure, since=trade.opened_at), "1m higher low confirmed after entry", 8)
        add(_has_higher_low(snapshot.qqq_2m_structure, since=trade.opened_at), "2m higher low confirmed after entry", 12)
        add(_five_minute_structure_broken(snapshot, side), "5m bearish structure broke", 40)
        required = int(cfg.get("minimum_aligned_markets", 3))
        add(snapshot.bearish_market_count < required, "Broader market stopped confirming puts", 8)
        add(bool(snapshot.vix_quote and (snapshot.vix_quote.net_change_percent or 0.0) <= -float(cfg.get("defense_vix_against_threshold_percent", 2.0))), "VIX collapsed against the put", 8)
        add(_wall_rejection(snapshot, side), "QQQ is rejecting near the put wall", 6)

    score = min(100.0, sum(weight for _, weight in signals))
    caution = float(cfg.get("defense_caution_score", 25.0))
    defensive = float(cfg.get("defense_defensive_score", 45.0))
    protect = float(cfg.get("defense_protect_score", 65.0))
    exit_score = float(cfg.get("defense_exit_score", 82.0))

    risk = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
    observed_bid = trade.current_option_price if current_option_bid is None else float(current_option_bid)
    peak_progress_r = (max(trade.highest_option_bid, observed_bid) - trade.entry_option_price) / risk
    current_progress_r = (observed_bid - trade.entry_option_price) / risk
    current_bid_buffer_r = max(0.0, float(cfg.get("defense_current_bid_buffer_r", 0.10)))

    def executable_lock(proposed: float) -> float | None:
        # A new stop cannot be placed above the current executable bid. Leave a
        # small configurable R buffer so tightening is realistic rather than a
        # synthetic fill at a price that is no longer available.
        maximum_now = current_progress_r - current_bid_buffer_r
        if maximum_now < 0:
            return None
        return round(max(0.0, min(proposed, maximum_now)), 2)

    if score >= exit_score:
        return DefenseAssessment(round(score, 1), "EXIT", "Exit: trend-change evidence is overwhelming", tuple(label for label, _ in signals), None, bool(cfg.get("defense_exit_enabled", True)))
    if score >= protect:
        proposed = max(float(cfg.get("defense_protect_min_lock_r", 1.0)), peak_progress_r * float(cfg.get("defense_protect_peak_lock_fraction", 0.60)))
        return DefenseAssessment(round(score, 1), "PROTECT", "Aggressively protect the winner", tuple(label for label, _ in signals), executable_lock(proposed), False)
    if score >= defensive:
        proposed = max(float(cfg.get("defense_defensive_min_lock_r", 0.5)), peak_progress_r * float(cfg.get("defense_defensive_peak_lock_fraction", 0.35)))
        return DefenseAssessment(round(score, 1), "DEFENSIVE", "Tighten the premium stop", tuple(label for label, _ in signals), executable_lock(proposed), False)
    if score >= caution:
        proposed = float(cfg.get("defense_caution_min_lock_r", 0.0)) if peak_progress_r >= 1.0 else None
        minimum = None if proposed is None else executable_lock(proposed)
        return DefenseAssessment(round(score, 1), "CAUTION", "Early trend-change warning", tuple(label for label, _ in signals), minimum, False)
    return DefenseAssessment(round(score, 1), "HEALTHY", "Normal structure and profit-lock management", tuple(label for label, _ in signals), None, False)


def defense_stop_price(trade: PaperTrade, assessment: DefenseAssessment) -> float:
    if assessment.minimum_lock_r is None:
        return trade.current_stop_option_price
    risk = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
    return round(max(trade.current_stop_option_price, trade.entry_option_price + assessment.minimum_lock_r * risk), 2)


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


def _has_lower_high(structure: Any, *, since: Any) -> bool:
    return bool(
        structure
        and structure.latest_lower_high is not None
        and structure.latest_lower_high_at is not None
        and structure.latest_lower_high_at >= since
    )


def _has_higher_low(structure: Any, *, since: Any) -> bool:
    return bool(
        structure
        and structure.latest_higher_low is not None
        and structure.latest_higher_low_at is not None
        and structure.latest_higher_low_at >= since
    )


def _five_minute_structure_broken(snapshot: LiveMarketSnapshot, side: str) -> bool:
    structure = snapshot.qqq_5m_structure
    if structure is None or structure.latest_completed_close is None:
        return False
    close = float(structure.latest_completed_close)
    buffer = max(0.01, snapshot.qqq_5m.atr14 * 0.10)
    if side == "CALL" and structure.latest_higher_low is not None:
        return close <= structure.latest_higher_low - buffer
    if side == "PUT" and structure.latest_lower_high is not None:
        return close >= structure.latest_lower_high + buffer
    return False


def _wall_rejection(snapshot: LiveMarketSnapshot, side: str) -> bool:
    gex = snapshot.gex
    if gex is None:
        return False
    price = snapshot.qqq_quote.price
    atr = max(snapshot.qqq_5m.atr14, 0.01)
    if side == "CALL" and gex.call_wall is not None:
        return abs(gex.call_wall - price) <= atr * 0.25 and snapshot.qqq_1m.close < snapshot.qqq_1m.ema9
    if side == "PUT" and gex.put_wall is not None:
        return abs(price - gex.put_wall) <= atr * 0.25 and snapshot.qqq_1m.close > snapshot.qqq_1m.ema9
    return False
