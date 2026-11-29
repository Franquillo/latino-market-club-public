from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from lmc_agent_trader.models import (
    DataQualityCheck, IndicatorSnapshot, LiveMarketSnapshot, MarketContextV2,
    OptionCandidate, QuoteSnapshot, TimeframeContextSnapshot,
)
from lmc_agent_trader.strategy.extreme_reversal import assess_extreme_bullish_reversal
from lmc_agent_trader.strategy.shadow_agent import evaluate_shadow_snapshot
from lmc_agent_trader.strategy.entry_setups import evaluate_entry_setups, select_triggered_setup
from lmc_agent_trader.strategy.regime import classify_market_regime

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 8, 19, 10, 18, tzinfo=ET).astimezone(timezone.utc)
RISK = {"entry_start_et": "09:45", "entry_cutoff_et": "15:15"}
STRATEGY = {
    "minimum_aligned_markets": 3,
    "maximum_vix_change_for_calls": 1.0,
    "minimum_vix_change_for_puts": 0.5,
    "require_spx_confirmation": True,
    "minimum_entry_score": 72.0,
    "strong_entry_score": 85.0,
    "watch_score": 55.0,
    "market_brain_minimum_entry_score": 55.0,
    "extreme_bullish_reversal_enabled": True,
    "extreme_reversal_15m_rsi_max": 30.0,
    "extreme_reversal_15m_close_z_max": -3.0,
    "extreme_reversal_15m_wick_z_max": -3.5,
    "extreme_reversal_15m_rvol_min": 1.5,
    "extreme_reversal_1h_rsi_max": 40.0,
    "extreme_reversal_min_rebound_atr": 0.50,
    "extreme_reversal_authority_score": 85.0,
    "entry_setups": {"EXTREME_BULLISH_REVERSAL": True},
}


def ind(interval, close, vwap, ema9, ema20, *, rsi, rvol=1.2, atr=1.0, slope=0.1, sma20=None, lower=None, last_low=None, bullish=None):
    return IndicatorSnapshot(
        symbol="QQQ", interval_minutes=interval, timestamp=NOW, close=close, vwap=vwap,
        ema9=ema9, ema20=ema20, atr14=atr, relative_volume=rvol, candle_count=120,
        adx14=28.0, atr_expansion=1.3, last_high=close + 0.2,
        last_low=close - 0.2 if last_low is None else last_low, rsi14=rsi,
        ema9_slope=slope, ema20_slope=slope / 2, sma20=sma20,
        bollinger_upper=None if sma20 is None or lower is None else sma20 + (sma20-lower),
        bollinger_lower=lower,
    )


def candidate(side):
    return OptionCandidate(
        symbol=f"QQQ_REV_{side}", put_call=side, description="test", expiration_date="2026-08-19",
        days_to_expiration=0, strike=715, delta=0.5 if side == "CALL" else -0.5,
        bid=2.00, ask=2.05, mark=2.025, volume=5000, open_interest=5000, spread=0.05, score=90,
    )


def context():
    hour = TimeframeContextSnapshot(
        timeframe="1H", close=714.0, trend="BEARISH", structure="LH_LL", score=-55.0,
        ema_alignment="BEARISH", rsi14=35.0, sma20=718.0, bollinger_lower=714.2,
        bollinger_upper=721.8, atr14=3.0, relative_volume=1.6, last_high=721.0, last_low=712.6,
    )
    return MarketContextV2(
        as_of=NOW, overall_direction="BEARISH", overall_score=-45.0,
        higher_timeframe_score=-20.0, session_score=-60.0, execution_score=-30.0,
        alignment_label="BEARISH", timeframes=(hour,), trade_style="TREND",
    )


def snap(*, confirmed=True):
    # 15m is a true capitulation bar: RSI 23, close/wick deeply below the 20/2 BB, RVOL 1.9x.
    q15 = ind(15, 713.5, 716.5, 714.0, 716.0, rsi=23.0, rvol=1.9, atr=2.0, slope=-0.8, sma20=717.0, lower=715.0, last_low=712.7)
    q5 = ind(5, 713.8, 716.0, 713.7, 715.0, rsi=28.0, rvol=1.7, atr=1.0, slope=-0.2, sma20=716.0, lower=713.5, last_low=712.7)
    if confirmed:
        q1 = ind(1, 714.8, 716.0, 714.5, 714.3, rsi=45.0, rvol=1.3, atr=0.35, slope=0.35, last_low=714.0)
        q2 = ind(2, 714.7, 716.0, 714.4, 714.9, rsi=42.0, rvol=1.4, atr=0.55, slope=0.25, last_low=713.9)
        price = 714.8
    else:
        q1 = ind(1, 713.1, 716.0, 713.4, 714.0, rsi=25.0, rvol=1.7, atr=0.35, slope=-0.25, last_low=712.8)
        q2 = ind(2, 713.2, 716.0, 713.6, 714.2, rsi=26.0, rvol=1.6, atr=0.55, slope=-0.20, last_low=712.8)
        price = 713.1
    bearish_spy = ind(5, 99.0, 100.0, 99.2, 99.8, rsi=35.0, rvol=1.2, atr=0.6, slope=-0.2)
    return LiveMarketSnapshot(
        collected_at=NOW, market_session="REGULAR",
        qqq_quote=QuoteSnapshot("QQQ", price, price-0.01, price+0.01, NOW),
        vix_quote=QuoteSnapshot("$VIX", 16.0, 15.99, 16.01, NOW, net_change_percent=3.0),
        qqq_1m=q1, qqq_2m=q2, qqq_5m=q5, qqq_15m=q15, spy_5m=bearish_spy,
        dia_5m=bearish_spy, iwm_5m=bearish_spy,
        option_chain_underlying_price=price, option_contract_count=100,
        checks=(DataQualityCheck("ok", True, "ok"),),
        call_candidate=candidate("CALL"), put_candidate=candidate("PUT"), context_v2=context(),
    )


def test_extreme_alone_arms_but_does_not_catch_falling_knife():
    assessment = assess_extreme_bullish_reversal(snap(confirmed=False), STRATEGY)
    assert assessment.active is True
    assert assessment.authorized is False
    assert assessment.phase in {"CAPITULATION", "REVERSAL_ARMED"}


def test_confirmed_capitulation_grants_countertrend_call_authority():
    s = snap(confirmed=True)
    assessment = assess_extreme_bullish_reversal(s, STRATEGY)
    assert assessment.authorized is True
    assert assessment.score >= 85.0
    decision = evaluate_shadow_snapshot(s, RISK, STRATEGY, now=NOW)
    assert decision.action == "CALL SETUP"
    assert decision.grade == "REVERSAL CALL"
    assert decision.selected_contract == "QQQ_REV_CALL"
    assert decision.market_brain_state["extreme_bullish_reversal"]["authorized"] is True


def test_active_capitulation_blocks_fresh_put_chasing_before_reversal_confirms():
    s = snap(confirmed=False)
    decision = evaluate_shadow_snapshot(s, RISK, STRATEGY, now=NOW)
    assert decision.action != "PUT SETUP"
    assert any("capitulation" in check.detail.lower() or "extreme" in check.detail.lower() for check in decision.put_checks if check.required and not check.passed)


def test_extreme_reversal_is_a_named_tactical_setup_even_if_regime_would_not_allow_it():
    s = snap(confirmed=True)
    decision = evaluate_shadow_snapshot(s, RISK, STRATEGY, now=NOW)
    regime = classify_market_regime(s, STRATEGY, now=NOW)
    assessments = evaluate_entry_setups(s, decision, regime, strategy_config=STRATEGY, simulation_config={"entry_library_enabled": True})
    selected = select_triggered_setup(assessments, require_tactical=True)
    assert selected is not None
    assert selected.name == "EXTREME_BULLISH_REVERSAL"
