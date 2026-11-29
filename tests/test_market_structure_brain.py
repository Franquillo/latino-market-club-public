from datetime import datetime, timedelta, timezone

from lmc_agent_trader.models import (
    DataQualityCheck,
    IndicatorSnapshot,
    LiveMarketSnapshot,
    MarketStructureSnapshot,
    OptionCandidate,
    QuoteSnapshot,
)
from lmc_agent_trader.strategy import (
    assess_market_structure,
    classify_market_regime,
    evaluate_entry_setups,
    evaluate_shadow_snapshot,
)

NOW = datetime(2026, 8, 6, 14, 48, tzinfo=timezone.utc)
RISK = {"entry_start_et": "09:45", "entry_cutoff_et": "15:15"}
STRATEGY = {
    "minimum_aligned_markets": 3,
    "maximum_vix_change_for_calls": 1.0,
    "minimum_vix_change_for_puts": 0.5,
    "require_spx_confirmation": True,
    "minimum_entry_score": 90.0,
    "strong_entry_score": 95.0,
    "watch_score": 55.0,
    "market_brain_minimum_entry_score": 55.0,
    "market_brain_reversal_confirmations": 2,
}


def ind(
    symbol: str,
    interval: int,
    close: float,
    vwap: float,
    ema9: float,
    ema20: float,
    slope: float,
    *,
    rsi: float = 50.0,
) -> IndicatorSnapshot:
    return IndicatorSnapshot(
        symbol=symbol,
        interval_minutes=interval,
        timestamp=NOW,
        close=close,
        vwap=vwap,
        ema9=ema9,
        ema20=ema20,
        atr14=0.73,
        relative_volume=0.53,
        candle_count=100,
        adx14=25.0,
        atr_expansion=1.18,
        last_high=close + 0.20,
        last_low=close - 0.20,
        rsi14=rsi,
        ema9_slope=slope,
    )


def candidate(side: str) -> OptionCandidate:
    return OptionCandidate(
        symbol=f"QQQ_TEST_{side}",
        put_call=side,
        description="test",
        expiration_date="2026-08-06",
        days_to_expiration=0,
        strike=717.0,
        delta=0.50 if side == "CALL" else -0.50,
        bid=2.00,
        ask=2.05,
        mark=2.025,
        volume=1000,
        open_interest=1000,
        spread=0.05,
        score=90.0,
    )


def healthy_bull_pullback() -> LiveMarketSnapshot:
    q1 = ind("QQQ", 1, 716.26, 715.04, 716.62, 716.92, -0.424, rsi=43.7)
    q2 = ind("QQQ", 2, 716.44, 714.80, 717.02, 717.01, -0.20, rsi=41.5)
    q5 = ind("QQQ", 5, 716.24, 715.00, 716.75, 717.12, -0.10, rsi=52.0)
    q15 = ind("QQQ", 15, 716.82, 714.50, 715.63, 714.77, 0.30, rsi=67.0)
    bearish_market = ind("SPY", 5, 499.0, 500.0, 499.0, 500.0, -0.10)
    structure = MarketStructureSnapshot(
        symbol="QQQ",
        interval_minutes=5,
        as_of=NOW,
        latest_completed_candle_at=NOW,
        latest_completed_close=716.24,
        latest_higher_low=715.50,
        latest_lower_high=718.00,
    )
    return LiveMarketSnapshot(
        collected_at=NOW,
        market_session="REGULAR",
        qqq_quote=QuoteSnapshot("QQQ", 716.26, 716.25, 716.27, NOW),
        vix_quote=QuoteSnapshot("$VIX", 15.50, 15.49, 15.51, NOW, net_change_percent=-1.96),
        qqq_1m=q1,
        qqq_2m=q2,
        qqq_5m=q5,
        qqq_15m=q15,
        spy_5m=bearish_market,
        dia_5m=IndicatorSnapshot(**{**bearish_market.__dict__, "symbol": "DIA"}),
        iwm_5m=IndicatorSnapshot(**{**bearish_market.__dict__, "symbol": "IWM"}),
        option_chain_underlying_price=716.26,
        option_contract_count=100,
        checks=(DataQualityCheck("ok", True, "ok"),),
        call_candidate=candidate("CALL"),
        put_candidate=candidate("PUT"),
        qqq_5m_structure=structure,
    )


def continuation_snapshot(pullback: LiveMarketSnapshot) -> LiveMarketSnapshot:
    q1 = ind("QQQ", 1, 717.35, 715.10, 716.90, 716.80, 0.15, rsi=55.0)
    q2 = ind("QQQ", 2, 717.20, 714.90, 716.95, 716.90, 0.05, rsi=52.0)
    q5 = ind("QQQ", 5, 717.35, 715.00, 716.80, 717.05, -0.05, rsi=56.0)
    return LiveMarketSnapshot(
        **{
            **pullback.__dict__,
            "qqq_quote": QuoteSnapshot("QQQ", 717.35, 717.34, 717.36, NOW),
            "qqq_1m": q1,
            "qqq_2m": q2,
            "qqq_5m": q5,
        }
    )


def test_healthy_pullback_keeps_bull_trend_and_arms_call_resumption():
    snap = healthy_bull_pullback()
    prior = {
        "primary_trend": "BULL",
        "phase": "BULL_IMPULSE",
        "reversal_count": 0,
        "trend_started_at": NOW.isoformat(),
    }
    decision = evaluate_shadow_snapshot(snap, RISK, STRATEGY, now=NOW, brain_state=prior)

    assert decision.action == "HOLD"
    assert decision.bias == "BULL PULLBACK"
    assert decision.primary_trend == "BULL"
    assert decision.trend_structure_intact is True
    assert decision.trend_entry_side == "CALL"
    assert decision.trend_entry_ready is False
    assert "2m bullish reclaim" in decision.trend_waiting_for
    assert decision.put_alignment < STRATEGY["minimum_entry_score"]

    setups = evaluate_entry_setups(
        snap,
        decision,
        classify_market_regime(snap, STRATEGY),
        strategy_config=STRATEGY,
        simulation_config={"trend_follow_entry_enabled": True},
    )
    brain_setup = next(item for item in setups if item.name == "MARKET_STRUCTURE_BRAIN")
    assert brain_setup.state == "ARMED"
    assert brain_setup.side == "CALL"


def test_pullback_resumption_enters_call_even_below_old_score_threshold():
    pullback = healthy_bull_pullback()
    first = evaluate_shadow_snapshot(
        pullback,
        RISK,
        STRATEGY,
        now=NOW,
        brain_state={"primary_trend": "BULL", "phase": "BULL_IMPULSE", "reversal_count": 0},
    )
    resumed = continuation_snapshot(pullback)
    decision = evaluate_shadow_snapshot(
        resumed,
        RISK,
        STRATEGY,
        now=NOW,
        brain_state=first.market_brain_state,
    )

    assert decision.market_phase == "BULL_CONTINUATION"
    assert decision.trend_entry_ready is True
    assert decision.action == "CALL SETUP"
    assert decision.call_alignment < STRATEGY["minimum_entry_score"]
    assert decision.selected_contract == "QQQ_TEST_CALL"

    setups = evaluate_entry_setups(
        resumed,
        decision,
        classify_market_regime(resumed, STRATEGY),
        strategy_config=STRATEGY,
        simulation_config={"trend_follow_entry_enabled": True},
    )
    brain_setup = next(item for item in setups if item.name == "MARKET_STRUCTURE_BRAIN")
    assert brain_setup.state == "TRIGGERED"


def test_one_broken_snapshot_does_not_flip_trend_but_two_confirm_reversal():
    base = healthy_bull_pullback()
    q1 = ind("QQQ", 1, 714.70, 715.10, 714.80, 715.20, -0.20)
    q2 = ind("QQQ", 2, 714.65, 715.10, 714.75, 715.25, -0.20)
    q5 = ind("QQQ", 5, 714.60, 715.20, 714.80, 715.30, -0.20)
    q15 = ind("QQQ", 15, 714.70, 715.10, 714.90, 715.40, -0.20)
    structure = MarketStructureSnapshot(
        "QQQ", 5, NOW, NOW, 714.60, latest_higher_low=715.50, latest_lower_high=716.50
    )
    broken = LiveMarketSnapshot(
        **{
            **base.__dict__,
            "qqq_quote": QuoteSnapshot("QQQ", 714.70, 714.69, 714.71, NOW),
            "qqq_1m": q1,
            "qqq_2m": q2,
            "qqq_5m": q5,
            "qqq_15m": q15,
            "qqq_5m_structure": structure,
        }
    )
    prior = {"primary_trend": "BULL", "phase": "BULL_PULLBACK", "reversal_count": 0}
    first = assess_market_structure(broken, prior, STRATEGY)
    second = assess_market_structure(broken, first.state, STRATEGY)

    assert first.primary_trend == "BULL"
    assert first.phase == "BULL_REVERSAL_WATCH"
    assert first.reversal_count == 1
    assert second.primary_trend == "BEAR"
    assert second.reversal_count == 0


def test_five_minute_break_without_fifteen_minute_confirmation_does_not_flip_durable_trend():
    base = healthy_bull_pullback()
    q1 = ind("QQQ", 1, 714.70, 715.10, 714.80, 715.20, -0.20)
    q2 = ind("QQQ", 2, 714.65, 715.10, 714.75, 715.25, -0.20)
    q5 = ind("QQQ", 5, 714.60, 715.20, 714.80, 715.30, -0.20)
    # 15m remains bullish: this is a broken 5m pullback, not yet a durable reversal.
    q15 = ind("QQQ", 15, 716.20, 715.10, 715.80, 715.40, 0.20)
    structure = MarketStructureSnapshot(
        "QQQ", 5, NOW, NOW, 714.60, latest_higher_low=715.50, latest_lower_high=716.50
    )
    snap = LiveMarketSnapshot(
        **{
            **base.__dict__,
            "qqq_quote": QuoteSnapshot("QQQ", 714.70, 714.69, 714.71, NOW),
            "qqq_1m": q1,
            "qqq_2m": q2,
            "qqq_5m": q5,
            "qqq_15m": q15,
            "qqq_5m_structure": structure,
        }
    )
    prior = {"primary_trend": "BULL", "phase": "BULL_PULLBACK", "reversal_count": 0}
    first = assess_market_structure(snap, prior, STRATEGY)
    second = assess_market_structure(snap, first.state, STRATEGY)

    assert first.primary_trend == "BULL"
    assert second.primary_trend == "BULL"
    assert second.reversal_count == 0


def test_bear_thesis_releases_to_range_before_full_bull_reversal():
    """Aug-19 regression: a broken bearish thesis must not stay sticky for hours."""
    base = healthy_bull_pullback()
    q1 = ind("QQQ", 1, 717.30, 716.20, 717.10, 716.80, 0.20, rsi=58)
    q2 = ind("QQQ", 2, 717.25, 716.10, 717.00, 716.70, 0.18, rsi=57)
    q5 = ind("QQQ", 5, 717.20, 716.00, 716.90, 716.60, 0.15, rsi=56)
    # 15m is challenged bullish by price/VWAP but its EMA stack has not fully
    # flipped yet, so this is enough to RELEASE BEAR, not enough for a full flip.
    q15 = ind("QQQ", 15, 717.10, 716.80, 716.70, 716.90, 0.05, rsi=52)
    structure = MarketStructureSnapshot(
        "QQQ", 5, NOW, NOW, 717.20,
        latest_higher_low=715.50,
        latest_lower_high=716.50,
        latest_lower_high_at=NOW - timedelta(minutes=5),
    )
    snap = LiveMarketSnapshot(**{
        **base.__dict__,
        "qqq_quote": QuoteSnapshot("QQQ", 717.30, 717.29, 717.31, NOW),
        "qqq_1m": q1,
        "qqq_2m": q2,
        "qqq_5m": q5,
        "qqq_15m": q15,
        "qqq_5m_structure": structure,
    })
    prior = {"primary_trend": "BEAR", "phase": "BEAR_PULLBACK", "reversal_count": 0}
    first = assess_market_structure(snap, prior, STRATEGY)
    second = assess_market_structure(snap, first.state, STRATEGY)

    assert first.primary_trend == "BEAR"
    assert first.phase == "BEAR_REVERSAL_WATCH"
    assert first.reversal_count == 1
    assert second.primary_trend == "RANGE"
    assert second.phase == "RANGE"
    assert second.reversal_count == 0


def test_stale_five_minute_pivot_expires_from_entry_authority():
    """Aug-19 regression: a 60+ minute lower high cannot anchor new PUT logic."""
    base = healthy_bull_pullback()
    q1 = ind("QQQ", 1, 717.30, 716.20, 717.10, 716.80, 0.20)
    q2 = ind("QQQ", 2, 717.25, 716.10, 717.00, 716.70, 0.18)
    q5 = ind("QQQ", 5, 717.20, 716.00, 716.90, 716.60, 0.15)
    q15 = ind("QQQ", 15, 717.10, 716.80, 716.70, 716.90, 0.05)
    structure = MarketStructureSnapshot(
        "QQQ", 5, NOW, NOW, 717.20,
        latest_lower_high=720.00,
        latest_lower_high_at=NOW - timedelta(minutes=65),
    )
    snap = LiveMarketSnapshot(**{
        **base.__dict__,
        "qqq_quote": QuoteSnapshot("QQQ", 717.30, 717.29, 717.31, NOW),
        "qqq_1m": q1,
        "qqq_2m": q2,
        "qqq_5m": q5,
        "qqq_15m": q15,
        "qqq_5m_structure": structure,
    })
    result = assess_market_structure(
        snap,
        {"primary_trend": "BEAR", "phase": "BEAR_IMPULSE", "reversal_count": 0},
        {**STRATEGY, "market_brain_structure_max_age_minutes": 30},
    )

    assert result.phase == "BEAR_REVERSAL_WATCH"
    assert result.invalidation_level is not None
    assert result.invalidation_level < 718.0
