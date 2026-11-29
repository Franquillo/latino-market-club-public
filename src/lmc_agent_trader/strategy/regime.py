from __future__ import annotations

from datetime import datetime
from typing import Any

from ..market_clock import as_eastern
from ..models import LiveMarketSnapshot, MarketRegimeAssessment


def classify_market_regime(
    snapshot: LiveMarketSnapshot,
    config: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> MarketRegimeAssessment:
    """Classify the current QQQ intraday environment with transparent rules.

    The classifier does not predict the next move. It labels the environment so
    entry modules can decide whether their setup belongs in it.
    """
    cfg = config or {}
    current = now or snapshot.collected_at
    current_et = as_eastern(current)
    minutes_from_open = 999
    if snapshot.session_open is not None:
        minutes_from_open = max(0, int((current - snapshot.session_open).total_seconds() / 60))

    q1 = snapshot.qqq_1m
    q2 = snapshot.qqq_2m or q1
    q5 = snapshot.qqq_5m
    q15 = snapshot.qqq_15m or q5
    price = snapshot.qqq_quote.price
    adx = q5.adx14 or 0.0
    rvol = q5.relative_volume or 0.0
    atr_expansion = q5.atr_expansion or 0.0
    rsi2 = q2.rsi14 if q2.rsi14 is not None else 50.0
    rsi5 = q5.rsi14 if q5.rsi14 is not None else 50.0
    extension = abs(price / max(q1.vwap, 0.01) - 1.0) * 100.0
    # 2m is the primary fast execution timeframe; 5m/15m carry structure.
    # The 1m chart remains useful for timing but no longer has unilateral veto
    # power over regime classification.
    aligned_up = q2.bullish and q5.bullish and q15.ema9 >= q15.ema20
    aligned_down = q2.bearish and q5.bearish and q15.ema9 <= q15.ema20
    micro_up = q1.bullish
    micro_down = q1.bearish
    health_total = max(1, len(snapshot.market_health_snapshots))
    bull_health = snapshot.bullish_market_count / health_total
    bear_health = snapshot.bearish_market_count / health_total
    gex = snapshot.gex
    negative_gamma = bool(gex and gex.regime == "NEGATIVE")
    positive_gamma = bool(gex and gex.regime == "POSITIVE")
    context = snapshot.context_v2
    session_context = 0.0 if context is None else context.session_score
    execution_context = 0.0 if context is None else context.execution_score
    htf_context = 0.0 if context is None else context.higher_timeframe_score

    trend_adx = float(cfg.get("regime_trend_adx", 22.0))
    opening_rvol = float(cfg.get("regime_opening_drive_rvol", 1.15))
    opening_minutes = int(cfg.get("regime_opening_drive_minutes", 60))
    range_adx = float(cfg.get("regime_range_max_adx", 18.0))
    exhaustion_extension = float(cfg.get("regime_exhaustion_extension_percent", 1.0))
    squeeze_rvol = float(cfg.get("regime_squeeze_rvol", 1.35))

    # Multi-timeframe compression and release is evaluated before legacy
    # intraday labels. Bollinger Bands inside Keltner Channels identify stored
    # compression; the release direction is confirmed by momentum and trend.
    if context is not None and context.squeeze_fired_timeframes:
        if execution_context >= 15 and session_context >= 5:
            return MarketRegimeAssessment(
                "SQUEEZE_EXPANSION_UP", "BULLISH", min(96.0, 72.0 + abs(execution_context) * 0.25),
                (f"Squeeze fired on {', '.join(context.squeeze_fired_timeframes)}", f"Session context {session_context:+.0f}", f"Higher-timeframe context {htf_context:+.0f}"),
                ("SQUEEZE_RELEASE", "BREAKOUT_RETEST", "FAILED_RETEST_CONTINUATION", "OPENING_RANGE_RETEST"), (),
            )
        if execution_context <= -15 and session_context <= -5:
            return MarketRegimeAssessment(
                "SQUEEZE_EXPANSION_DOWN", "BEARISH", min(96.0, 72.0 + abs(execution_context) * 0.25),
                (f"Squeeze fired on {', '.join(context.squeeze_fired_timeframes)}", f"Session context {session_context:+.0f}", f"Higher-timeframe context {htf_context:+.0f}"),
                ("SQUEEZE_RELEASE", "BREAKOUT_RETEST", "FAILED_RETEST_CONTINUATION", "OPENING_RANGE_RETEST"), (),
            )
    if context is not None and context.compression_timeframes and not context.squeeze_fired_timeframes and abs(execution_context) < 25:
        return MarketRegimeAssessment(
            "MULTI_TIMEFRAME_COMPRESSION", "NEUTRAL", 80.0,
            (f"Compression on {', '.join(context.compression_timeframes)}", f"Execution context {execution_context:+.0f}", "Wait for expansion and direction"),
            ("SQUEEZE_RELEASE", "BREAKOUT_RETEST"), ("EMA_PULLBACK", "FAILED_RETEST_CONTINUATION"),
        )

    # Violent negative-gamma directional expansions take priority.
    if negative_gamma and aligned_up and rvol >= squeeze_rvol and adx >= trend_adx:
        reasons = (
            "Negative gamma can amplify directional moves",
            f"2m/5m bullish alignment; 1m {'confirms' if micro_up else 'mixed'}; ADX {adx:.1f}",
            f"5m relative volume {rvol:.2f}",
        )
        return MarketRegimeAssessment(
            "SHORT_SQUEEZE", "BULLISH", _confidence(88, bull_health, rvol, adx), reasons,
            ("BREAKOUT_RETEST", "EMA_PULLBACK", "FAILED_RETEST_CONTINUATION", "SQUEEZE_RELEASE"), ("VWAP_RECLAIM",),
        )
    if negative_gamma and aligned_down and rvol >= squeeze_rvol and adx >= trend_adx:
        reasons = (
            "Negative gamma can amplify directional moves",
            f"2m/5m bearish alignment; 1m {'confirms' if micro_down else 'mixed'}; ADX {adx:.1f}",
            f"5m relative volume {rvol:.2f}",
        )
        return MarketRegimeAssessment(
            "BEAR_CASCADE", "BEARISH", _confidence(88, bear_health, rvol, adx), reasons,
            ("BREAKOUT_RETEST", "EMA_PULLBACK", "FAILED_RETEST_CONTINUATION", "SQUEEZE_RELEASE"), ("VWAP_RECLAIM",),
        )

    if minutes_from_open <= opening_minutes and rvol >= opening_rvol and adx >= trend_adx:
        if aligned_up and bull_health >= 0.5:
            return MarketRegimeAssessment(
                "OPENING_DRIVE_UP", "BULLISH", _confidence(82, bull_health, rvol, adx),
                (f"First {opening_minutes} minutes", f"RVOL {rvol:.2f}", "Short timeframes aligned up"),
                ("BREAKOUT_RETEST", "EMA_PULLBACK", "FAILED_RETEST_CONTINUATION", "SQUEEZE_RELEASE"), ("VWAP_RECLAIM",),
            )
        if aligned_down and bear_health >= 0.5:
            return MarketRegimeAssessment(
                "OPENING_DRIVE_DOWN", "BEARISH", _confidence(82, bear_health, rvol, adx),
                (f"First {opening_minutes} minutes", f"RVOL {rvol:.2f}", "Short timeframes aligned down"),
                ("BREAKOUT_RETEST", "EMA_PULLBACK", "FAILED_RETEST_CONTINUATION", "SQUEEZE_RELEASE"), ("VWAP_RECLAIM",),
            )

    # Exhaustion means the move is still directional but chasing is dangerous.
    near_call_wall = bool(gex and gex.call_wall is not None and abs(gex.call_wall - price) <= max(q5.atr14, 0.01) * 0.35)
    near_put_wall = bool(gex and gex.put_wall is not None and abs(price - gex.put_wall) <= max(q5.atr14, 0.01) * 0.35)
    if aligned_up and extension >= exhaustion_extension and rsi2 >= 72 and rsi5 >= 65 and (near_call_wall or atr_expansion >= 1.2):
        return MarketRegimeAssessment(
            "EXHAUSTION_UP", "BULLISH", min(95.0, 70.0 + extension * 10.0),
            (f"VWAP extension {extension:.2f}%", f"2m RSI {rsi2:.1f}; 5m RSI {rsi5:.1f}", "Chase risk elevated"),
            ("EMA_PULLBACK",), ("BREAKOUT_RETEST", "VWAP_RECLAIM"),
        )
    if aligned_down and extension >= exhaustion_extension and rsi2 <= 28 and rsi5 <= 35 and (near_put_wall or atr_expansion >= 1.2):
        return MarketRegimeAssessment(
            "EXHAUSTION_DOWN", "BEARISH", min(95.0, 70.0 + extension * 10.0),
            (f"VWAP extension {extension:.2f}%", f"2m RSI {rsi2:.1f}; 5m RSI {rsi5:.1f}", "Chase risk elevated"),
            ("EMA_PULLBACK",), ("BREAKOUT_RETEST", "VWAP_RECLAIM"),
        )

    if aligned_up and adx >= trend_adx and bull_health >= 0.5:
        return MarketRegimeAssessment(
            "TREND_UP", "BULLISH", _confidence(78, bull_health, max(rvol, 0.7), adx),
            (f"2m/5m trend aligned up; 1m {'confirms' if micro_up else 'mixed'}", f"5m ADX {adx:.1f}", f"Bullish market alignment {snapshot.bullish_market_count}/{health_total}"),
            ("EMA_PULLBACK", "BREAKOUT_RETEST", "VWAP_RECLAIM", "FAILED_RETEST_CONTINUATION", "OPENING_RANGE_RETEST", "SQUEEZE_RELEASE", "LEVEL_REJECTION"), (),
        )
    if aligned_down and adx >= trend_adx and bear_health >= 0.5:
        return MarketRegimeAssessment(
            "TREND_DOWN", "BEARISH", _confidence(78, bear_health, max(rvol, 0.7), adx),
            (f"2m/5m trend aligned down; 1m {'confirms' if micro_down else 'mixed'}", f"5m ADX {adx:.1f}", f"Bearish market alignment {snapshot.bearish_market_count}/{health_total}"),
            ("EMA_PULLBACK", "BREAKOUT_RETEST", "VWAP_RECLAIM", "FAILED_RETEST_CONTINUATION", "OPENING_RANGE_RETEST", "SQUEEZE_RELEASE", "LEVEL_REJECTION"), (),
        )

    ema_separation = abs(q5.ema9 - q5.ema20) / max(price, 0.01) * 100.0
    if adx <= range_adx and ema_separation <= float(cfg.get("regime_range_ema_separation_percent", 0.12)):
        confidence = 72.0 + (range_adx - adx) * 1.1 + (8.0 if positive_gamma else 0.0)
        return MarketRegimeAssessment(
            "RANGE", "NEUTRAL", min(94.0, confidence),
            (f"5m ADX {adx:.1f}", f"5m EMA separation {ema_separation:.3f}%", "Positive gamma supports pinning" if positive_gamma else "Directional conviction is weak"),
            ("VWAP_RECLAIM", "LEVEL_REJECTION"), ("BREAKOUT_RETEST", "SQUEEZE_RELEASE"),
        )

    if atr_expansion and atr_expansion < float(cfg.get("regime_compression_atr_expansion", 0.78)) and adx < trend_adx:
        return MarketRegimeAssessment(
            "COMPRESSION", "NEUTRAL", 72.0,
            (f"ATR expansion only {atr_expansion:.2f}x", f"ADX {adx:.1f}", "Waiting for expansion"),
            ("BREAKOUT_RETEST", "SQUEEZE_RELEASE"), ("EMA_PULLBACK", "VWAP_RECLAIM", "FAILED_RETEST_CONTINUATION"),
        )

    direction = "BULLISH" if bull_health > bear_health else "BEARISH" if bear_health > bull_health else "NEUTRAL"
    return MarketRegimeAssessment(
        "MIXED", direction, 45.0,
        ("Timeframes or market-health signals are not aligned", f"ADX {adx:.1f}", f"RVOL {rvol:.2f}"),
        ("FAILED_RETEST_CONTINUATION", "LEVEL_REJECTION", "VWAP_RECLAIM", "OPENING_RANGE_RETEST"), (),
    )


def _confidence(base: float, alignment: float, rvol: float, adx: float) -> float:
    value = base + max(0.0, alignment - 0.5) * 18.0 + max(0.0, min(rvol, 2.0) - 1.0) * 5.0 + max(0.0, adx - 22.0) * 0.35
    return round(max(0.0, min(99.0, value)), 1)
