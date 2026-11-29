from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from lmc_agent_trader.models import AgentDecision
from lmc_agent_trader.simulation import ShadowTradingEngine
from lmc_agent_trader.storage import Database

from test_paper_engine import OPTIONS, STRATEGY, decision, option_chain, snapshot, structure

ET = ZoneInfo("America/New_York")


def test_shadow_records_one_trade_per_setup_episode_and_reopens_after_reset(tmp_path):
    db = Database(tmp_path / "shadow.db")
    simulation = {
        "trend_follow_entry_enabled": True,
        "trend_follow_min_aligned_timeframes": 2,
        "entry_library_enabled": False,
        "require_tactical_entry_trigger": False,
        "premium_stop_percent": 0.25,
        "contracts_per_trade": 2,
        "shadow_contracts_per_trade": 2,
        "shadow_max_hold_minutes": 45,
        "per_contract_fee_dollars": 0.65,
        "profit_lock_enabled": True,
        "structure_buffer_atr_multiple": 0.10,
        "force_exit_minutes_before_close": 15,
    }
    bot = ShadowTradingEngine(db, simulation, OPTIONS, STRATEGY)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, qqq_structure=structure(now))

    first = bot.process(snap, decision(now), chain)
    assert first.action == "SHADOW_ENTERED"
    assert len(first.opened_ids) == 1

    tick = now + timedelta(seconds=1)
    chain2 = option_chain(tick, bid=2.00, ask=2.05)
    second = bot.process(snapshot(tick, chain2, qqq_structure=structure(tick)), decision(tick), chain2)
    assert second.opened_ids == ()
    assert len(db.open_shadow_trades()) == 1

    reset_at = tick + timedelta(seconds=1)
    hold = AgentDecision(reset_at, "HOLD", 40.0, "RANGE", (), (), grade="HOLD")
    reset_chain = option_chain(reset_at, bid=1.95, ask=2.00)
    bot.process(snapshot(reset_at, reset_chain, qqq_structure=structure(reset_at)), hold, reset_chain)

    stop_at = reset_at + timedelta(seconds=1)
    stop_chain = option_chain(stop_at, bid=1.50, ask=1.55)
    closed = bot.process(snapshot(stop_at, stop_chain, qqq_structure=structure(stop_at)), hold, stop_chain)
    assert closed.action == "SHADOW_EXITED"
    assert len(db.open_shadow_trades()) == 0

    fresh_at = stop_at + timedelta(seconds=1)
    fresh_chain = option_chain(fresh_at)
    fresh = bot.process(snapshot(fresh_at, fresh_chain, qqq_structure=structure(fresh_at)), decision(fresh_at), fresh_chain)
    assert fresh.action == "SHADOW_ENTERED"
    assert len(fresh.opened_ids) == 1
    assert db.shadow_trades_today("2026-08-04") == 2
