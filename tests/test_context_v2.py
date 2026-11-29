from lmc_agent_trader.broker import MockBroker
from lmc_agent_trader.config import load_json
from lmc_agent_trader.data import MarketDataEngine
from dataclasses import replace
from datetime import datetime, timezone

from lmc_agent_trader.strategy import evaluate_shadow_snapshot


def bundle(tmp_path=None):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    return (
        load_json(root / "config/risk.json"),
        load_json(root / "config/data.json"),
        load_json(root / "config/options.json"),
        load_json(root / "config/gex.json"),
        load_json(root / "config/strategy.json"),
    )


def test_context_v2_builds_all_ten_timeframes_and_reference_levels():
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    assert snapshot.context_v2 is not None
    assert [item.timeframe for item in snapshot.context_v2.timeframes] == [
        "MONTHLY", "WEEKLY", "DAILY", "4H", "1H", "30M", "15M", "5M", "2M", "1M"
    ]
    assert snapshot.context_v2.levels is not None
    assert snapshot.context_v2.levels.previous_day_high is not None
    assert snapshot.context_v2.levels.previous_week_high is not None
    assert snapshot.context_v2.levels.previous_month_high is not None


def test_decision_exposes_component_scores_and_gex_is_soft():
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    snapshot = replace(snapshot, market_session="REGULAR")
    fixed_now = datetime(2026, 8, 6, 15, 0, tzinfo=timezone.utc)
    decision = evaluate_shadow_snapshot(snapshot, risk, strategy, gex_config=gex, now=fixed_now)
    assert 0 <= decision.context_score <= 100
    assert 0 <= decision.session_score <= 100
    assert 0 <= decision.location_score <= 100
    gex_checks = [check for check in decision.call_checks + decision.put_checks if check.category == "GEX"]
    assert gex_checks
    assert all(not check.required for check in gex_checks)


def test_primary_trend_trigger_and_all_pattern_modules_are_evaluated():
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    decision = evaluate_shadow_snapshot(snapshot, risk, strategy, gex_config=gex)
    from lmc_agent_trader.strategy import classify_market_regime, evaluate_entry_setups
    regime = classify_market_regime(snapshot, strategy)
    setups = evaluate_entry_setups(snapshot, decision, regime, strategy_config=strategy, simulation_config={})
    assert {item.name for item in setups} == {
        "MARKET_STRUCTURE_BRAIN", "TREND_FOLLOW", "EMA_PULLBACK", "VWAP_RECLAIM", "BREAKOUT_RETEST",
        "FAILED_RETEST_CONTINUATION", "OPENING_RANGE_RETEST",
        "SQUEEZE_RELEASE", "LEVEL_REJECTION", "EXTREME_BULLISH_REVERSAL",
    }


def test_session_context_is_a_hard_direction_gate_not_just_a_score():
    from lmc_agent_trader.models import MarketContextV2
    from lmc_agent_trader.strategy.shadow_agent import _context_authority_check
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    assert snapshot.context_v2 is not None
    bullish_context = replace(
        snapshot.context_v2,
        session_score=70.0,
        higher_timeframe_score=80.0,
    )
    snapshot = replace(snapshot, context_v2=bullish_context)

    call_gate = _context_authority_check(snapshot, "CALL", strategy, 12)
    put_gate = _context_authority_check(snapshot, "PUT", strategy, 12)

    assert call_gate.required and call_gate.passed
    assert put_gate.required and not put_gate.passed


def test_strong_session_plus_execution_can_override_hostile_higher_timeframes():
    from lmc_agent_trader.strategy.shadow_agent import _context_authority_check
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    assert snapshot.context_v2 is not None
    bearish_intraday = replace(
        snapshot.context_v2,
        session_score=-26.0,
        execution_score=-50.0,
        higher_timeframe_score=57.9,
    )
    snapshot = replace(snapshot, context_v2=bearish_intraday)

    put_gate = _context_authority_check(snapshot, "PUT", strategy, 12)
    call_gate = _context_authority_check(snapshot, "CALL", strategy, 12)

    assert put_gate.required and put_gate.passed
    assert call_gate.required and not call_gate.passed
    assert "intraday override requires session +25.0 + execution +25.0" in put_gate.detail


def test_higher_timeframe_override_requires_execution_confirmation():
    from lmc_agent_trader.strategy.shadow_agent import _context_authority_check
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    assert snapshot.context_v2 is not None
    mixed_execution = replace(
        snapshot.context_v2,
        session_score=-35.0,
        execution_score=10.0,
        higher_timeframe_score=57.9,
    )
    snapshot = replace(snapshot, context_v2=mixed_execution)

    put_gate = _context_authority_check(snapshot, "PUT", strategy, 12)

    assert put_gate.required and not put_gate.passed


def test_execution_strength_alone_cannot_override_hostile_session_or_htf():
    from lmc_agent_trader.strategy.shadow_agent import _context_authority_check
    risk, data, options, gex, strategy = bundle()
    snapshot = MarketDataEngine(MockBroker(), risk, data, options, gex).collect()
    assert snapshot.context_v2 is not None
    weak_session = replace(
        snapshot.context_v2,
        session_score=-20.0,
        execution_score=-80.0,
        higher_timeframe_score=57.9,
    )
    snapshot = replace(snapshot, context_v2=weak_session)

    put_gate = _context_authority_check(snapshot, "PUT", strategy, 12)

    assert put_gate.required and not put_gate.passed
