from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from lmc_agent_trader.models import (
    DataQualityCheck,
    GexLevel,
    GexSnapshot,
    IndicatorSnapshot,
    LiveMarketSnapshot,
    OptionCandidate,
    QuoteSnapshot,
)
from lmc_agent_trader.strategy import evaluate_shadow_snapshot


ET = ZoneInfo("America/New_York")
RISK = {"entry_start_et": "09:45", "entry_cutoff_et": "15:15"}
STRATEGY = {
    "minimum_aligned_markets": 3,
    "maximum_vix_change_for_calls": 1.0,
    "minimum_vix_change_for_puts": 0.5,
    "maximum_vwap_extension_percent": 2.0,
    "require_spx_confirmation": True,
}


def indicator(symbol: str, *, bullish: bool = True, interval: int = 5) -> IndicatorSnapshot:
    if bullish:
        close, vwap, ema9, ema20 = 101.0, 100.0, 100.8, 100.2
    else:
        close, vwap, ema9, ema20 = 99.0, 100.0, 99.2, 99.8
    return IndicatorSnapshot(
        symbol=symbol,
        interval_minutes=interval,
        timestamp=datetime.now(timezone.utc),
        close=close,
        vwap=vwap,
        ema9=ema9,
        ema20=ema20,
        atr14=0.5,
        relative_volume=1.2,
        candle_count=100,
        adx14=30.0,
        atr_expansion=1.1,
        last_high=101.3 if bullish else 99.3,
        last_low=100.7 if bullish else 98.7,
    )


def candidate(side: str) -> OptionCandidate:
    return OptionCandidate(
        symbol=f"QQQ_TEST_{side}",
        put_call=side,
        description="test",
        expiration_date="2026-08-04",
        days_to_expiration=0,
        strike=101,
        delta=0.5,
        bid=2.0,
        ask=2.05,
        mark=2.025,
        volume=5000,
        open_interest=5000,
        spread=0.05,
        score=90,
    )


def snapshot() -> LiveMarketSnapshot:
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    return LiveMarketSnapshot(
        collected_at=now,
        market_session="REGULAR",
        qqq_quote=QuoteSnapshot("QQQ", 101.2, 101.19, 101.21, now),
        vix_quote=QuoteSnapshot("$VIX", 15.0, 14.99, 15.01, now, net_change_percent=-0.5),
        qqq_1m=indicator("QQQ", interval=1),
        qqq_5m=indicator("QQQ"),
        spy_5m=indicator("SPY"),
        dia_5m=indicator("DIA"),
        iwm_5m=indicator("IWM"),
        option_chain_underlying_price=101.2,
        option_contract_count=100,
        checks=(DataQualityCheck("all good", True, "ok"),),
        call_candidate=candidate("CALL"),
        put_candidate=candidate("PUT"),
    )


def test_call_setup_when_all_automatic_rules_align():
    snap = snapshot()
    decision = evaluate_shadow_snapshot(snap, RISK, STRATEGY, now=snap.collected_at)
    assert decision.action == "CALL SETUP"
    assert decision.selected_contract == "QQQ_TEST_CALL"
    assert decision.call_alignment >= 85.0
    assert decision.grade == "STRONG CALL"
    assert decision.hard_rules_passed is True


def _range_snapshot() -> LiveMarketSnapshot:
    snap = snapshot()
    q5 = IndicatorSnapshot(**{
        **snap.qqq_5m.__dict__,
        "close": 101.0,
        "vwap": 100.0,
        "ema9": 100.10,
        "ema20": 100.00,
        "adx14": 12.0,
    })
    return LiveMarketSnapshot(**{**snap.__dict__, "qqq_5m": q5, "qqq_15m": q5})


def test_range_directional_entry_uses_stricter_floor():
    snap = _range_snapshot()
    decision = evaluate_shadow_snapshot(
        snap,
        RISK,
        {**STRATEGY, "range_directional_entry_floor": 100.0},
        now=snap.collected_at,
    )
    assert decision.regime_name == "RANGE"
    assert decision.action == "HOLD"


def test_range_directional_confidence_is_capped_and_never_strong():
    snap = _range_snapshot()
    decision = evaluate_shadow_snapshot(
        snap,
        RISK,
        {
            **STRATEGY,
            "range_directional_entry_floor": 0.0,
            "range_directional_confidence_cap": 79.0,
        },
        now=snap.collected_at,
    )
    assert decision.regime_name == "RANGE"
    assert decision.action == "CALL SETUP"
    assert decision.call_alignment > 79.0
    assert decision.confidence == 79.0
    assert decision.grade == "CALL"


def test_waits_until_entry_window():
    snap = snapshot()
    before = datetime(2026, 8, 4, 9, 37, tzinfo=ET).astimezone(timezone.utc)
    decision = evaluate_shadow_snapshot(snap, RISK, STRATEGY, now=before)
    assert decision.action == "WAITING"


def test_kill_switch_pauses_agent():
    snap = snapshot()
    decision = evaluate_shadow_snapshot(
        snap, RISK, STRATEGY, kill_switch_active=True, now=snap.collected_at
    )
    assert decision.action == "PAUSED"
    assert "kill switch" in decision.blockers[0].lower()


def test_gex_checks_are_visible_but_cannot_block_price_action_entry():
    snap = snapshot()
    gex = GexSnapshot(
        as_of=snap.collected_at,
        underlying_price=101.2,
        net_gex=25_000_000.0,
        call_gex=40_000_000.0,
        put_gex=-15_000_000.0,
        regime='POSITIVE',
        call_wall=101.3,
        put_wall=99.0,
        dominant_gamma_strike=101.0,
        local_flip_strike=100.5,
        contracts_used=500,
        levels=(GexLevel(101.0, 20_000_000.0, -5_000_000.0, 15_000_000.0),),
    )
    snap = LiveMarketSnapshot(**{**snap.__dict__, 'gex': gex})
    decision = evaluate_shadow_snapshot(
        snap, RISK, STRATEGY, now=snap.collected_at,
        gex_config={
            'enabled': True,
            'hard_filter_enabled': True,
            'wall_buffer_atr_multiple': 0.10,
            'minimum_room_to_wall_atr': 0.35,
        },
    )
    assert decision.action == 'CALL SETUP'
    gex_checks = [check for check in decision.call_checks if check.category == 'GEX']
    assert gex_checks
    assert all(not check.required for check in gex_checks)
    assert all(check.name not in decision.hard_failures for check in gex_checks)


def test_trade_checklist_contains_pass_and_wait_rows():
    snap = snapshot()
    decision = evaluate_shadow_snapshot(snap, RISK, STRATEGY, now=snap.collected_at)
    assert decision.call_checks
    assert all(hasattr(check, 'detail') for check in decision.call_checks)
    assert any(check.passed for check in decision.call_checks)
    assert any(not check.passed for check in decision.put_checks)


def test_extension_and_vix_are_soft_modifiers_not_hard_blocks():
    snap = snapshot()
    snap = LiveMarketSnapshot(**{
        **snap.__dict__,
        "qqq_quote": QuoteSnapshot("QQQ", 101.2, 101.19, 101.21, snap.collected_at),
        "vix_quote": QuoteSnapshot("$VIX", 16.0, 15.99, 16.01, snap.collected_at, net_change_percent=2.4),
    })
    decision = evaluate_shadow_snapshot(snap, RISK, STRATEGY, now=snap.collected_at)
    assert decision.action == "CALL SETUP"
    soft = [check for check in decision.call_checks if not check.required]
    assert any(check.name == "VIX confirmation" and check.status in {"CAUTION", "PENALTY"} for check in soft)
    assert any(check.name == "VWAP extension / chase risk" for check in soft)
    assert all(check.name not in decision.hard_failures for check in soft)
