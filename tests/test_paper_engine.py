from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lmc_agent_trader.data.options import select_option_candidate
from lmc_agent_trader.models import (
    AgentDecision,
    DataQualityCheck,
    IndicatorSnapshot,
    LiveMarketSnapshot,
    MarketStructureSnapshot,
    QuoteSnapshot,
)
from lmc_agent_trader.simulation import PaperTradingEngine
from lmc_agent_trader.storage import Database

ET = ZoneInfo("America/New_York")
RISK = {
    "allowed_underlyings": ["QQQ"],
    "allowed_instruments": ["LONG_CALL", "LONG_PUT"],
    "max_contracts_per_trade": 1,
    "max_open_positions": 1,
    "max_trades_per_day": 2,
    "max_consecutive_losses": 2,
    "max_daily_loss_dollars": 75.0,
    "max_weekly_loss_dollars": 200.0,
    "max_quote_age_seconds": 15,
    "min_reward_to_risk": 0.0,
    "enforce_min_reward_to_risk": False,
    "max_option_spread_dollars": 0.15,
    "entry_start_et": "09:45",
    "entry_cutoff_et": "15:15",
    "allow_market_orders": False,
    "max_risk_per_trade_dollars": 75.0,
}
SIM = {
    "trend_follow_entry_enabled": False,
    "premium_stop_percent": 0.25,
    "fixed_profit_target_enabled": False,
    "structure_exit_enabled": True,
    "structure_buffer_atr_multiple": 0.10,
    "stagnation_minutes": 30,
    "stagnation_min_progress_r": 0.5,
    "stagnation_min_weakening_signals": 2,
    "data_failure_exit_enabled": True,
    "force_exit_minutes_before_close": 15,
    "minimum_minutes_between_trades": 0,
    "max_simulated_debit_dollars": 1000.0,
    "per_contract_fee_dollars": 0.65,
}
STRATEGY = {"minimum_aligned_markets": 3}
OPTIONS = {
    "allowed_dtes": [0], "preferred_dte": 0, "target_delta": 0.5,
    "min_abs_delta": 0.35, "max_abs_delta": 0.70, "min_volume": 50,
    "max_spread_dollars": 0.20,
    "max_spread_percent": 8.0, "max_premium_dollars": 10.0,
    "max_option_quote_age_seconds": 60, "require_quote_timestamp": True,
    "minimum_candidate_score": 0,
}


def indicator(symbol: str, now: datetime, bullish: bool = True, interval: int = 5):
    close, vwap, ema9, ema20 = (
        (711.1, 710.8, 711.0, 710.9)
        if bullish
        else (709.8, 710.8, 710.0, 710.7)
    )
    return IndicatorSnapshot(symbol, interval, now, close, vwap, ema9, ema20, 0.5, 1.2, 100)


def option_chain(now: datetime, *, bid: float = 2.00, ask: float = 2.05):
    ts = int(now.timestamp() * 1000)
    call = {"symbol": "C711", "description": "QQQ 711 Call", "strikePrice": 711, "daysToExpiration": 0, "delta": .50, "bid": bid, "ask": ask, "mark": (bid+ask)/2, "totalVolume": 5000, "openInterest": 5000, "quoteTimeInLong": ts}
    put = {"symbol": "P711", "description": "QQQ 711 Put", "strikePrice": 711, "daysToExpiration": 0, "delta": -.50, "bid": bid, "ask": ask, "mark": (bid+ask)/2, "totalVolume": 5000, "openInterest": 5000, "quoteTimeInLong": ts}
    return {"underlyingPrice": 711.0, "callExpDateMap": {"2026-08-04:0": {"711.0": [call]}}, "putExpDateMap": {"2026-08-04:0": {"711.0": [put]}}}


def structure(now: datetime, *, higher_low: float | None = 710.0, lower_high: float | None = 712.0, completed_close: float = 711.0):
    return MarketStructureSnapshot(
        symbol="QQQ",
        interval_minutes=5,
        as_of=now,
        latest_completed_candle_at=now - timedelta(minutes=5),
        latest_completed_close=completed_close,
        latest_higher_low=higher_low,
        latest_higher_low_at=None if higher_low is None else now - timedelta(minutes=15),
        latest_lower_high=lower_high,
        latest_lower_high_at=None if lower_high is None else now - timedelta(minutes=15),
        confirmed_swing_lows=3,
        confirmed_swing_highs=3,
    )


def snapshot(
    now: datetime,
    chain: dict,
    *,
    bullish: bool = True,
    qqq_structure: MarketStructureSnapshot | None = None,
    data_ready: bool = True,
):
    call = select_option_candidate(chain, "CALL", OPTIONS, now=now, underlying_price=711.0)
    put = select_option_candidate(chain, "PUT", OPTIONS, now=now, underlying_price=711.0)
    q1 = indicator("QQQ", now, bullish=bullish, interval=1)
    q5 = indicator("QQQ", now, bullish=bullish)
    return LiveMarketSnapshot(
        collected_at=now, market_session="REGULAR",
        qqq_quote=QuoteSnapshot("QQQ", 711.0 if bullish else 709.7, 710.99, 711.01, now),
        vix_quote=QuoteSnapshot("$VIX", 15.0, 14.99, 15.01, now, net_change_percent=-.5),
        qqq_1m=q1, qqq_5m=q5, spy_5m=indicator("SPY", now, bullish=bullish),
        dia_5m=indicator("DIA", now, bullish=bullish), iwm_5m=indicator("IWM", now, bullish=bullish),
        option_chain_underlying_price=711.0, option_contract_count=2,
        checks=(DataQualityCheck("ok", data_ready, "ok" if data_ready else "failed"),),
        call_candidate=call, put_candidate=put,
        session_close=datetime(now.year, now.month, now.day, 16, 0, tzinfo=ET).astimezone(timezone.utc),
        qqq_5m_structure=qqq_structure,
    )


def decision(now: datetime, side: str = "CALL"):
    return AgentDecision(now, f"{side} SETUP", 100.0, "BULLISH" if side == "CALL" else "BEARISH", ("all aligned",), (), f"{side[0]}711")


def engine(tmp_path: Path):
    db = Database(tmp_path / "paper.db")
    return db, PaperTradingEngine(db, RISK, SIM, OPTIONS, STRATEGY)


def test_enters_at_ask_with_emergency_stop_and_no_fixed_target(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    result = bot.process(snapshot(now, chain, qqq_structure=structure(now)), decision(now), chain, kill_switch_active=False)
    assert result.action == "ENTERED"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.entry_option_price == 2.05
    assert trade.initial_stop_option_price == 1.54
    assert trade.target_option_price == 0.0
    assert trade.moved_to_breakeven is False
    assert trade.structure_kind == "HIGHER_LOW"
    assert trade.structure_reference_price == 710.0
    assert trade.structure_exit_price == 709.95


def test_entry_does_not_arm_stale_five_minute_structure_pivot(tmp_path):
    db = Database(tmp_path / "stale-structure.db")
    bot = PaperTradingEngine(
        db, RISK, SIM, OPTIONS,
        {**STRATEGY, "market_brain_structure_max_age_minutes": 30.0},
    )
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    stale = MarketStructureSnapshot(
        symbol="QQQ",
        interval_minutes=5,
        as_of=now,
        latest_completed_candle_at=now - timedelta(minutes=5),
        latest_completed_close=711.0,
        latest_higher_low=710.0,
        latest_higher_low_at=now - timedelta(minutes=65),
        latest_lower_high=712.0,
        latest_lower_high_at=now - timedelta(minutes=65),
    )
    result = bot.process(
        snapshot(now, chain, qqq_structure=stale), decision(now), chain,
        kill_switch_active=False,
    )
    assert result.action == "ENTERED"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.structure_kind is None
    assert trade.structure_reference_price is None



def test_primary_chart_trend_enters_even_when_optional_pattern_library_is_disabled(tmp_path):
    db = Database(tmp_path / "trend-paper.db")
    sim = {
        **SIM,
        "entry_library_enabled": False,
        "trend_follow_entry_enabled": True,
        "trend_follow_min_aligned_timeframes": 2,
        "require_tactical_entry_trigger": False,
    }
    strategy = {
        **STRATEGY,
        "entry_setups": {
            "EMA_PULLBACK": False, "VWAP_RECLAIM": False, "BREAKOUT_RETEST": False,
            "FAILED_RETEST_CONTINUATION": False, "OPENING_RANGE_RETEST": False,
            "SQUEEZE_RELEASE": False, "LEVEL_REJECTION": False,
        },
    }
    bot = PaperTradingEngine(db, RISK, sim, OPTIONS, strategy)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, qqq_structure=structure(now))
    q2 = indicator("QQQ", now, bullish=True, interval=2)
    lagging_q5 = IndicatorSnapshot(**{
        **snap.qqq_5m.__dict__,
        "close": 711.1, "vwap": 710.8, "ema9": 710.9, "ema20": 711.0,
        "adx14": 30.6, "relative_volume": 1.28, "atr_expansion": 1.50,
    })
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_2m": q2, "qqq_5m": lagging_q5})

    result = bot.process(snap, decision(now), chain, kill_switch_active=False)

    assert result.action == "ENTERED"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.setup_name == "TREND_FOLLOW"
    assert "Chart Trend Follow" in trade.entry_reason

def test_exits_at_bid_on_premium_emergency_stop(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    first = option_chain(now)
    bot.process(snapshot(now, first), decision(now), first, kill_switch_active=False)
    later = now + timedelta(minutes=2)
    chain = option_chain(later, bid=1.50, ask=1.55)
    result = bot.process(snapshot(later, chain), decision(later), chain, kill_switch_active=False)
    assert result.action == "EXITED"
    assert "PREMIUM EMERGENCY STOP" in result.message
    assert result.closed_trade is not None
    assert result.closed_trade.exit_option_price == 1.50
    assert result.closed_trade.realized_pnl == -56.3


def test_profit_lock_ladder_raises_stop_without_fixed_target(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain, qqq_structure=structure(now)), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(minutes=3)
    chain2 = option_chain(later, bid=3.50, ask=3.55)
    result = bot.process(snapshot(later, chain2, qqq_structure=structure(later, completed_close=711.5)), decision(later), chain2, kill_switch_active=False)
    assert result.action == "MANAGING"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.moved_to_breakeven is True
    assert trade.target_option_price == 0.0
    assert trade.current_stop_option_price == 3.07


def test_entry_177_peak_256_locks_one_r_profit_at_221(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    first = option_chain(now, bid=1.76, ask=1.77)
    bot.process(snapshot(now, first, qqq_structure=structure(now)), decision(now), first, kill_switch_active=False)
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.entry_option_price == 1.77
    assert trade.initial_stop_option_price == 1.33

    later = now + timedelta(minutes=4)
    second = option_chain(later, bid=2.56, ask=2.57)
    result = bot.process(snapshot(later, second, qqq_structure=structure(later, completed_close=711.5)), decision(later), second, kill_switch_active=False)
    assert result.action == "MANAGING"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.current_stop_option_price == 2.21
    events = db.paper_events_for_trade(trade.id)
    assert any(row["event_type"] == "PROFIT_LOCK_RATCHET" for row in events)


def test_profit_lock_never_moves_backward(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    first = option_chain(now, bid=1.76, ask=1.77)
    bot.process(snapshot(now, first, qqq_structure=structure(now)), decision(now), first, kill_switch_active=False)
    later = now + timedelta(minutes=4)
    second = option_chain(later, bid=2.56, ask=2.57)
    bot.process(snapshot(later, second, qqq_structure=structure(later, completed_close=711.5)), decision(later), second, kill_switch_active=False)
    later2 = later + timedelta(minutes=2)
    third = option_chain(later2, bid=2.30, ask=2.31)
    result = bot.process(snapshot(later2, third, qqq_structure=structure(later2, completed_close=711.5)), decision(later2), third, kill_switch_active=False)
    assert result.action == "MANAGING"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.current_stop_option_price == 2.21


def test_structure_ratchets_up_and_never_moves_backward_for_call(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain, qqq_structure=structure(now, higher_low=710.0)), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(minutes=20)
    chain2 = option_chain(later, bid=2.30, ask=2.35)
    newer = structure(later, higher_low=710.60, completed_close=711.2)
    bot.process(snapshot(later, chain2, qqq_structure=newer), decision(later), chain2, kill_switch_active=False)
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.structure_reference_price == 710.60
    assert trade.structure_exit_price == 710.55

    later2 = later + timedelta(minutes=20)
    chain3 = option_chain(later2, bid=2.40, ask=2.45)
    lower = structure(later2, higher_low=710.20, completed_close=711.1)
    bot.process(snapshot(later2, chain3, qqq_structure=lower), decision(later2), chain3, kill_switch_active=False)
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.structure_reference_price == 710.60


def test_intrabar_quote_below_level_does_not_exit_without_completed_close_break(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain, qqq_structure=structure(now, higher_low=710.0)), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(minutes=5)
    chain2 = option_chain(later, bid=2.10, ask=2.15)
    snap = snapshot(later, chain2, qqq_structure=structure(later, higher_low=710.0, completed_close=710.10))
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_quote": QuoteSnapshot("QQQ", 709.70, 709.69, 709.71, later)})
    result = bot.process(snap, decision(later), chain2, kill_switch_active=False)
    assert result.action == "MANAGING"


def test_completed_five_minute_close_breaks_higher_low_exit(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain, qqq_structure=structure(now, higher_low=710.0)), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(minutes=10)
    chain2 = option_chain(later, bid=2.20, ask=2.25)
    result = bot.process(
        snapshot(later, chain2, qqq_structure=structure(later, higher_low=710.0, completed_close=709.90)),
        decision(later),
        chain2,
        kill_switch_active=False,
    )
    assert result.action == "EXITED"
    assert "5M STRUCTURE BREAK" in result.message


def test_stagnation_exit_only_when_trade_fails_to_reach_half_r_and_weakens(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(minutes=31)
    chain2 = option_chain(later, bid=2.10, ask=2.15)
    result = bot.process(snapshot(later, chain2, bullish=False), decision(later), chain2, kill_switch_active=False)
    assert result.action == "EXITED"
    assert "STAGNATION EXIT" in result.message


def test_kill_switch_flattens_open_simulated_position(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(minutes=1)
    chain2 = option_chain(later, bid=1.95, ask=2.00)
    result = bot.process(snapshot(later, chain2), decision(later), chain2, kill_switch_active=True)
    assert result.action == "EXITED"
    assert "KILL SWITCH" in result.message


def test_transient_data_failure_preserves_stop_and_persistent_context_failure_tightens_once(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)
    original = db.get_open_paper_trade().current_stop_option_price

    first_bad = now + timedelta(seconds=1)
    chain2 = option_chain(first_bad, bid=1.95, ask=2.00)
    result = bot.process(snapshot(first_bad, chain2, data_ready=False), decision(first_bad), chain2, kill_switch_active=False)
    assert result.action == "DATA WATCH"
    assert db.get_open_paper_trade().current_stop_option_price == original

    second_bad = now + timedelta(seconds=5)
    chain3 = option_chain(second_bad, bid=1.95, ask=2.00)
    result = bot.process(snapshot(second_bad, chain3, data_ready=False), decision(second_bad), chain3, kill_switch_active=False)
    assert result.action == "DATA WATCH"
    assert db.get_open_paper_trade().current_stop_option_price == original

    third_bad = now + timedelta(seconds=9)
    chain4 = option_chain(third_bad, bid=1.95, ask=2.00)
    result = bot.process(snapshot(third_bad, chain4, data_ready=False), decision(third_bad), chain4, kill_switch_active=False)
    assert result.action == "DATA DEFENSE"
    tightened = db.get_open_paper_trade().current_stop_option_price
    assert tightened > original

    fourth_bad = now + timedelta(seconds=10)
    chain5 = option_chain(fourth_bad, bid=1.96, ask=2.01)
    bot.process(snapshot(fourth_bad, chain5, data_ready=False), decision(fourth_bad), chain5, kill_switch_active=False)
    assert db.get_open_paper_trade().current_stop_option_price == tightened

    persistent = now + timedelta(seconds=13)
    chain6 = option_chain(persistent, bid=1.95, ask=2.00)
    result = bot.process(snapshot(persistent, chain6, data_ready=False), decision(persistent), chain6, kill_switch_active=False)
    assert result.action == "DATA DEFENSE"
    assert db.get_open_paper_trade() is not None
    assert db.get_open_paper_trade().current_stop_option_price == tightened
    assert db.get_state("kill_switch", "false") == "false"


def test_persistent_missing_held_bid_exits_when_executable_bid_returns(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)

    for seconds in (1, 5, 9, 13):
        later = now + timedelta(seconds=seconds)
        result = bot.process(snapshot(later, {}, data_ready=False), decision(later), {}, kill_switch_active=False)
    assert result.action == "SAFETY EXIT PENDING"
    assert db.get_open_paper_trade() is not None

    recovered = now + timedelta(seconds=14)
    live = option_chain(recovered, bid=1.95, ask=2.00)
    result = bot.process(snapshot(recovered, live, data_ready=True), decision(recovered), live, kill_switch_active=False)
    assert result.action == "EXITED"
    assert "DATA SAFETY EXIT" in result.message
    assert db.get_state("kill_switch", "false") == "false"


def test_missing_held_quote_uses_data_watch_without_immediate_stop_change(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)
    original = db.get_open_paper_trade().current_stop_option_price
    later = now + timedelta(seconds=1)
    result = bot.process(snapshot(later, {}, data_ready=False), decision(later), {}, kill_switch_active=False)
    assert result.action == "DATA WATCH"
    assert db.get_open_paper_trade().current_stop_option_price == original
    assert db.get_state("kill_switch", "false") == "false"


def test_manual_kill_without_bid_waits_for_executable_exit(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)
    later = now + timedelta(seconds=1)
    result = bot.process(snapshot(later, {}, data_ready=False), decision(later), {}, kill_switch_active=True)
    assert result.action == "KILL EXIT PENDING"
    assert db.get_open_paper_trade() is not None


def test_data_recovery_requires_two_healthy_observations(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    bot.process(snapshot(now, chain), decision(now), chain, kill_switch_active=False)
    degraded = now + timedelta(seconds=1)
    chain2 = option_chain(degraded, bid=2.00, ask=2.05)
    bot.process(snapshot(degraded, chain2, data_ready=False), decision(degraded), chain2, kill_switch_active=False)

    recovered1 = degraded + timedelta(seconds=2)
    chain3 = option_chain(recovered1, bid=2.05, ask=2.10)
    result = bot.process(snapshot(recovered1, chain3, data_ready=True), decision(recovered1), chain3, kill_switch_active=False)
    assert result.action == "DATA RECOVERY"
    assert db.get_state("paper_data_defense_1", "") != ""

    recovered2 = recovered1 + timedelta(seconds=1)
    chain4 = option_chain(recovered2, bid=2.06, ask=2.11)
    result = bot.process(snapshot(recovered2, chain4, data_ready=True), decision(recovered2), chain4, kill_switch_active=False)
    assert result.action == "MANAGING"
    assert db.get_state("paper_data_defense_1", "") == ""


def test_v090_three_contract_pullback_entry(tmp_path):
    risk = {**RISK, "max_contracts_per_trade": 3, "max_trades_per_day": 15, "max_risk_per_trade_dollars": 200.0, "max_daily_loss_dollars": 300.0, "max_weekly_loss_dollars": 800.0}
    sim = {**SIM, "contracts_per_trade": 3, "entry_trigger_enabled": True, "pullback_ema_tolerance_percent": 0.15, "max_simulated_debit_dollars": 3000.0, "normal_daily_trade_limit": 10, "extended_daily_trade_limit": 15}
    db = Database(tmp_path / "v090.db")
    bot = PaperTradingEngine(db, risk, sim, OPTIONS, STRATEGY)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    result = bot.process(snapshot(now, chain, qqq_structure=structure(now)), decision(now), chain, kill_switch_active=False)
    assert result.action == "ENTERED"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.quantity == 3
    assert round(trade.entry_fee, 2) == 1.95
    assert trade.max_risk_dollars <= 200.0


def test_v090_trigger_arms_when_not_near_ema_and_no_breakout_history(tmp_path):
    risk = {**RISK, "max_contracts_per_trade": 3, "max_trades_per_day": 15, "max_risk_per_trade_dollars": 200.0}
    sim = {**SIM, "contracts_per_trade": 3, "entry_trigger_enabled": True, "pullback_ema_tolerance_percent": 0.05, "max_simulated_debit_dollars": 3000.0}
    db = Database(tmp_path / "armed.db")
    bot = PaperTradingEngine(db, risk, sim, OPTIONS, STRATEGY)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, qqq_structure=structure(now))
    far_q1 = IndicatorSnapshot("QQQ", 1, now, 711.0, 709.0, 709.0, 708.5, 0.5, 1.2, 100)
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_1m": far_q1, "qqq_quote": QuoteSnapshot("QQQ", 711.0, 710.99, 711.01, now)})
    result = bot.process(snap, decision(now), chain, kill_switch_active=False)
    assert result.action == "ARMED"
    assert "waiting" in result.message.lower()
    assert db.get_open_paper_trade() is None


def test_same_setup_must_reset_before_managed_reentry(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    first = option_chain(now)
    assert bot.process(snapshot(now, first), decision(now), first, kill_switch_active=False).action == "ENTERED"

    stopped_at = now + timedelta(minutes=1)
    stopped_chain = option_chain(stopped_at, bid=1.50, ask=1.55)
    assert bot.process(snapshot(stopped_at, stopped_chain), decision(stopped_at), stopped_chain, kill_switch_active=False).action == "EXITED"

    repeated_at = stopped_at + timedelta(seconds=1)
    repeated_chain = option_chain(repeated_at)
    blocked = bot.process(snapshot(repeated_at, repeated_chain), decision(repeated_at), repeated_chain, kill_switch_active=False)
    assert blocked.action == "BLOCKED"
    assert any("has not reset" in item for item in blocked.blockers)

    reset_at = repeated_at + timedelta(seconds=1)
    hold = AgentDecision(reset_at, "HOLD", 50.0, "RANGE", (), (), grade="HOLD")
    assert bot.process(snapshot(reset_at, option_chain(reset_at)), hold, option_chain(reset_at), kill_switch_active=False).action == "FLAT"

    fresh_at = reset_at + timedelta(seconds=1)
    fresh_chain = option_chain(fresh_at)
    entered = bot.process(snapshot(fresh_at, fresh_chain), decision(fresh_at), fresh_chain, kill_switch_active=False)
    assert entered.action == "ENTERED"
    assert db.paper_trades_today("2026-08-04") == 2


def test_context_only_trigger_is_armed_when_tactical_confirmation_is_required(tmp_path):
    db = Database(tmp_path / "tactical-required.db")
    sim = {
        **SIM,
        "entry_library_enabled": False,
        "trend_follow_entry_enabled": True,
        "trend_follow_min_aligned_timeframes": 2,
        "require_tactical_entry_trigger": True,
    }
    bot = PaperTradingEngine(db, RISK, sim, OPTIONS, STRATEGY)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, qqq_structure=structure(now))
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_2m": indicator("QQQ", now, bullish=True, interval=2)})
    result = bot.process(snap, decision(now), chain, kill_switch_active=False)
    assert result.action == "ARMED"
    assert "tactical execution trigger" in result.message


def test_anti_chase_blocks_overextended_high_rsi_call(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain)
    q1 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__,
        "rsi14": 74.0,
        "ema9": 710.70,
        "atr14": 0.50,
    })
    q2 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__,
        "interval_minutes": 2,
        "rsi14": 72.0,
        "ema9": 710.75,
        "atr14": 0.50,
    })
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_1m": q1, "qqq_2m": q2})
    blockers = bot._anti_chase_blockers(snap, "CALL", "LEVEL_REJECTION")
    assert blockers
    assert "Anti-chase protection" in blockers[0]


def test_fast_early_half_r_move_locks_fee_adjusted_breakeven(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "fast_profit_protection_enabled": True,
        "fast_profit_trigger_r": 0.50,
        "fast_profit_window_seconds": 90,
        "fast_profit_lock_r": 0.0,
    })
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    first = option_chain(now, bid=2.00, ask=2.05)
    bot.process(snapshot(now, first), decision(now), first, kill_switch_active=False)
    later = now + timedelta(seconds=30)
    second = option_chain(later, bid=2.31, ask=2.36)
    result = bot.process(snapshot(later, second), decision(later), second, kill_switch_active=False)
    assert result.action == "MANAGING"
    trade = db.get_open_paper_trade()
    assert trade is not None
    assert trade.current_stop_option_price == bot._fee_adjusted_breakeven(trade)


def test_post_exit_option_quote_is_captured_at_five_minutes(tmp_path):
    db, bot = engine(tmp_path)
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    first = option_chain(now)
    bot.process(snapshot(now, first), decision(now), first, kill_switch_active=False)
    exit_at = now + timedelta(minutes=1)
    stopped = option_chain(exit_at, bid=1.50, ask=1.55)
    closed = bot.process(snapshot(exit_at, stopped), decision(exit_at), stopped, kill_switch_active=False)
    assert closed.action == "EXITED"

    capture_at = exit_at + timedelta(minutes=5)
    followup = option_chain(capture_at, bid=2.40, ask=2.45)
    hold = AgentDecision(capture_at, "HOLD", 50.0, "RANGE", (), (), grade="HOLD")
    bot.process(snapshot(capture_at, followup), hold, followup, kill_switch_active=False)
    rows = db.post_exit_quotes_for_trade_ids([closed.closed_trade.id])
    assert len(rows) == 1
    assert rows[0]["horizon_minutes"] == 5
    assert rows[0]["option_bid"] == 2.40


def test_daily_consecutive_loss_count_resets_on_new_trading_date(tmp_path):
    db = Database(tmp_path / "daily-loss.db")
    def add_loss(trade_day: str, opened_at: datetime, symbol: str):
        trade = db.open_paper_trade(
            side="CALL", option_symbol=symbol, option_description=symbol, strike=711,
            expiration_date=trade_day, days_to_expiration=0, quantity=1,
            opened_at=opened_at, trading_date_et=trade_day, trading_week_et="2026-08-03",
            entry_underlying_price=711, entry_option_price=2.00,
            initial_stop_option_price=1.50, target_option_price=0.0,
            entry_reason="test", max_risk_dollars=50, entry_fee=0.65,
            option_bid=2.00, option_ask=2.05, quote_at=opened_at,
        )
        db.close_paper_trade(
            trade.id, closed_at=opened_at + timedelta(minutes=1),
            exit_underlying_price=710, exit_option_price=1.50,
            exit_reason="test loss", exit_fee=0.65,
        )
    day1 = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    add_loss("2026-08-04", day1, "C1")
    add_loss("2026-08-04", day1 + timedelta(minutes=5), "C2")
    day2 = datetime(2026, 8, 5, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    assert db.consecutive_paper_losses_for_date("2026-08-04") == 2
    assert db.consecutive_paper_losses_for_date("2026-08-05") == 0
    add_loss("2026-08-05", day2, "C3")
    assert db.consecutive_paper_losses_for_date("2026-08-05") == 1


def test_anti_chase_blocks_day_high_chase_even_without_extreme_rsi(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "anti_chase_enabled": True,
        "anti_chase_day_extreme_buffer_atr": 0.25,
        "anti_chase_day_extreme_min_extension_atr": 0.05,
    })
    now = datetime(2026, 8, 4, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain)
    q1 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__,
        "rsi14": 55.0,
        "ema9": 710.90,
        "atr14": 0.50,
    })
    quote = QuoteSnapshot(
        "QQQ", 711.0, 710.99, 711.01, now,
        day_high=711.05,
        day_low=709.0,
    )
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_quote": quote, "qqq_1m": q1})

    blockers = bot._anti_chase_blockers(snap, "CALL", "LEVEL_REJECTION")

    assert any("day-extreme veto" in blocker for blocker in blockers)


def _trend_anti_chase_snapshot(now, chain, *, extension_atr: float, rsi1: float, rsi2: float):
    snap = snapshot(now, chain, qqq_structure=structure(now))
    atr = 0.50
    price = snap.qqq_quote.price
    q1 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__,
        "rsi14": rsi1,
        "ema9": price - 0.10,
        "ema20": price - 0.20,
        "atr14": atr,
        "adx14": 30.0,
        "relative_volume": 1.20,
    })
    q2_ema9 = price - extension_atr * atr
    q2 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__,
        "interval_minutes": 2,
        "rsi14": rsi2,
        "close": price + 0.05,
        "vwap": price - 0.30,
        "ema9": q2_ema9,
        "ema20": q2_ema9 - 0.10,
        "atr14": atr,
        "adx14": 30.0,
        "relative_volume": 1.20,
    })
    q5 = IndicatorSnapshot(**{
        **snap.qqq_5m.__dict__,
        "close": price + 0.05,
        "vwap": price - 0.40,
        "ema9": price - 0.20,
        "ema20": price - 0.30,
        "atr14": atr,
        "adx14": 30.0,
        "relative_volume": 1.20,
    })
    q15 = IndicatorSnapshot(**{
        **q5.__dict__,
        "interval_minutes": 15,
        "ema9": price - 0.30,
        "ema20": price - 0.40,
    })
    return LiveMarketSnapshot(**{**snap.__dict__, "qqq_1m": q1, "qqq_2m": q2, "qqq_5m": q5, "qqq_15m": q15})


def test_adaptive_anti_chase_allows_hot_rsi_when_trend_retest_is_only_half_atr_extended(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "anti_chase_enabled": True,
        "anti_chase_rsi_threshold": 72.0,
        "anti_chase_1m_confirmation_rsi_threshold": 70.0,
        "anti_chase_trend_reset_2m_rsi_threshold": 80.0,
        "anti_chase_trend_reset_1m_rsi_threshold": 75.0,
        "anti_chase_trend_reset_extension_atr": 1.0,
    })
    now = datetime(2026, 8, 4, 10, 30, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = _trend_anti_chase_snapshot(now, chain, extension_atr=0.50, rsi1=76.0, rsi2=81.0)
    blockers = bot._anti_chase_blockers(snap, "CALL", "BREAKOUT_RETEST")
    assert not any("confirmed exhaustion veto" in blocker for blocker in blockers)


def test_adaptive_anti_chase_blocks_same_trend_retest_when_over_one_atr_and_both_rsi_confirm(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "anti_chase_enabled": True,
        "anti_chase_trend_reset_2m_rsi_threshold": 80.0,
        "anti_chase_trend_reset_1m_rsi_threshold": 75.0,
        "anti_chase_trend_reset_extension_atr": 1.0,
    })
    now = datetime(2026, 8, 4, 10, 30, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = _trend_anti_chase_snapshot(now, chain, extension_atr=1.15, rsi1=76.0, rsi2=81.0)
    blockers = bot._anti_chase_blockers(snap, "CALL", "BREAKOUT_RETEST")
    assert any("confirmed exhaustion veto" in blocker for blocker in blockers)
    assert any("2m RSI 81 confirmed by 1m RSI 76" in blocker for blocker in blockers)


def test_one_minute_rsi_alone_cannot_veto_entry(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({"anti_chase_enabled": True})
    now = datetime(2026, 8, 4, 10, 30, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = _trend_anti_chase_snapshot(now, chain, extension_atr=1.25, rsi1=90.0, rsi2=60.0)
    blockers = bot._anti_chase_blockers(snap, "CALL", "BREAKOUT_RETEST")
    assert not any("confirmed exhaustion veto" in blocker for blocker in blockers)


def test_protected_fee_only_breakeven_is_neutral_for_consecutive_loss_streak(tmp_path):
    db = Database(tmp_path / "protected-neutral.db")
    opened = datetime(2026, 8, 18, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    trade = db.open_paper_trade(
        side="PUT", option_symbol="P718", option_description="QQQ 718 Put", strike=718,
        expiration_date="2026-08-18", days_to_expiration=0, quantity=2,
        opened_at=opened, trading_date_et="2026-08-18", trading_week_et="2026-08-17",
        entry_underlying_price=718.0, entry_option_price=2.52,
        initial_stop_option_price=1.89, target_option_price=0.0,
        entry_reason="test", max_risk_dollars=128.6, entry_fee=1.30,
        option_bid=2.50, option_ask=2.52, quote_at=opened,
        setup_name="FAILED_RETEST_CONTINUATION",
    )
    db.update_open_paper_trade(
        trade.id, option_bid=3.42, option_ask=3.44, quote_at=opened + timedelta(seconds=30),
        current_stop=2.53, moved_to_breakeven=True,
    )
    closed = db.close_paper_trade(
        trade.id, closed_at=opened + timedelta(minutes=2), exit_underlying_price=717.9,
        exit_option_price=2.53, exit_reason="fee-adjusted breakeven stop", exit_fee=1.30,
    )
    assert closed.realized_pnl == -0.60
    assert db.consecutive_paper_losses_for_date("2026-08-18") == 0


def test_breakeven_flag_does_not_hide_a_real_slippage_loss(tmp_path):
    db = Database(tmp_path / "protected-real-loss.db")
    opened = datetime(2026, 8, 18, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    trade = db.open_paper_trade(
        side="PUT", option_symbol="P718", option_description="QQQ 718 Put", strike=718,
        expiration_date="2026-08-18", days_to_expiration=0, quantity=2,
        opened_at=opened, trading_date_et="2026-08-18", trading_week_et="2026-08-17",
        entry_underlying_price=718.0, entry_option_price=2.52,
        initial_stop_option_price=1.89, target_option_price=0.0,
        entry_reason="test", max_risk_dollars=128.6, entry_fee=1.30,
        option_bid=2.50, option_ask=2.52, quote_at=opened,
        setup_name="FAILED_RETEST_CONTINUATION",
    )
    db.update_open_paper_trade(
        trade.id, option_bid=3.00, option_ask=3.02, quote_at=opened + timedelta(seconds=30),
        current_stop=2.53, moved_to_breakeven=True,
    )
    closed = db.close_paper_trade(
        trade.id, closed_at=opened + timedelta(minutes=2), exit_underlying_price=718.2,
        exit_option_price=2.45, exit_reason="gap/slippage through protected stop", exit_fee=1.30,
    )
    assert closed.realized_pnl < -2.60
    assert db.consecutive_paper_losses_for_date("2026-08-18") == 1


def test_same_direction_reentry_cannot_bypass_reset_by_switching_setup_name(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config["same_direction_reentry_requires_reset"] = True
    opened = datetime(2026, 8, 18, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    trade = db.open_paper_trade(
        side="PUT", option_symbol="P718", option_description="QQQ 718 Put", strike=718,
        expiration_date="2026-08-18", days_to_expiration=0, quantity=1,
        opened_at=opened, trading_date_et="2026-08-18", trading_week_et="2026-08-17",
        entry_underlying_price=718.0, entry_option_price=2.00,
        initial_stop_option_price=1.50, target_option_price=0.0,
        entry_reason="test", max_risk_dollars=51.3, entry_fee=0.65,
        option_bid=1.98, option_ask=2.00, quote_at=opened,
        setup_name="FAILED_RETEST_CONTINUATION",
    )
    closed = db.close_paper_trade(
        trade.id, closed_at=opened + timedelta(minutes=1), exit_underlying_price=718.1,
        exit_option_price=1.50, exit_reason="stop", exit_fee=0.65,
    )
    bot._set_reentry_guard(closed)

    blocker = bot._reentry_blocker("PUT", "BREAKOUT_RETEST")
    assert blocker is not None
    assert "has not reset" in blocker
    assert "FAILED_RETEST_CONTINUATION" in blocker
    assert "BREAKOUT_RETEST" in blocker


def test_same_direction_reentry_releases_after_tactical_trigger_clears(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config["same_direction_reentry_requires_reset"] = True
    opened = datetime(2026, 8, 18, 10, 0, tzinfo=ET).astimezone(timezone.utc)
    trade = db.open_paper_trade(
        side="PUT", option_symbol="P718", option_description="QQQ 718 Put", strike=718,
        expiration_date="2026-08-18", days_to_expiration=0, quantity=1,
        opened_at=opened, trading_date_et="2026-08-18", trading_week_et="2026-08-17",
        entry_underlying_price=718.0, entry_option_price=2.00,
        initial_stop_option_price=1.50, target_option_price=0.0,
        entry_reason="test", max_risk_dollars=51.3, entry_fee=0.65,
        option_bid=1.98, option_ask=2.00, quote_at=opened,
        setup_name="FAILED_RETEST_CONTINUATION",
    )
    closed = db.close_paper_trade(
        trade.id, closed_at=opened + timedelta(minutes=1), exit_underlying_price=718.1,
        exit_option_price=1.50, exit_reason="stop", exit_fee=0.65,
    )
    bot._set_reentry_guard(closed)
    bot._observe_reentry_reset("PUT", None, opened + timedelta(minutes=2))
    assert bot._reentry_blocker("PUT", "BREAKOUT_RETEST") is None


def test_continuation_put_is_blocked_when_5m_and_15m_are_exhausted(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "anti_chase_enabled": True,
        "anti_chase_5m_extreme_rsi_threshold": 25.0,
        "anti_chase_15m_extreme_rsi_threshold": 20.0,
    })
    now = datetime(2026, 8, 18, 10, 30, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, bullish=False, qqq_structure=structure(now))
    q1 = IndicatorSnapshot(**{**snap.qqq_1m.__dict__, "rsi14": 42.0})
    q2 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__, "interval_minutes": 2, "rsi14": 40.0,
        "close": 709.7, "vwap": 710.8, "ema9": 709.9, "ema20": 710.2,
        "atr14": 0.50, "adx14": 31.0, "relative_volume": 1.2,
    })
    q5 = IndicatorSnapshot(**{
        **snap.qqq_5m.__dict__, "rsi14": 22.9,
        "close": 709.7, "vwap": 710.8, "ema9": 710.0, "ema20": 710.4,
        "atr14": 0.50, "adx14": 31.0, "relative_volume": 1.2,
    })
    q15 = IndicatorSnapshot(**{
        **q5.__dict__, "interval_minutes": 15, "rsi14": 13.3,
        "ema9": 710.2, "ema20": 710.6,
    })
    snap = LiveMarketSnapshot(**{
        **snap.__dict__, "qqq_1m": q1, "qqq_2m": q2, "qqq_5m": q5, "qqq_15m": q15,
    })

    blockers = bot._anti_chase_blockers(snap, "PUT", "BREAKOUT_RETEST")

    assert any("higher-timeframe exhaustion veto" in blocker for blocker in blockers)
    assert any("2m RSI 40.0, 5m RSI 22.9, 15m RSI 13.3" in blocker for blocker in blockers)


def test_continuation_put_not_blocked_by_htf_rule_when_15m_has_reset(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "anti_chase_enabled": True,
        "anti_chase_5m_extreme_rsi_threshold": 25.0,
        "anti_chase_15m_extreme_rsi_threshold": 20.0,
    })
    now = datetime(2026, 8, 18, 10, 30, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, bullish=False, qqq_structure=structure(now))
    q5 = IndicatorSnapshot(**{**snap.qqq_5m.__dict__, "rsi14": 22.9})
    q15 = IndicatorSnapshot(**{**q5.__dict__, "interval_minutes": 15, "rsi14": 31.0})
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_5m": q5, "qqq_15m": q15})

    blockers = bot._anti_chase_blockers(snap, "PUT", "BREAKOUT_RETEST")

    assert not any("higher-timeframe exhaustion veto" in blocker for blocker in blockers)


def test_failed_retest_continuation_preserves_aug18_trade45_style_reset(tmp_path):
    db, bot = engine(tmp_path)
    bot.simulation_config.update({
        "anti_chase_enabled": True,
        "anti_chase_5m_extreme_rsi_threshold": 25.0,
        "anti_chase_15m_extreme_rsi_threshold": 20.0,
        "anti_chase_rsi_threshold": 72.0,
    })
    now = datetime(2026, 8, 18, 10, 9, tzinfo=ET).astimezone(timezone.utc)
    chain = option_chain(now)
    snap = snapshot(now, chain, bullish=False, qqq_structure=structure(now))
    q1 = IndicatorSnapshot(**{**snap.qqq_1m.__dict__, "rsi14": 37.7})
    q2 = IndicatorSnapshot(**{
        **snap.qqq_1m.__dict__, "interval_minutes": 2, "rsi14": 30.8,
        "close": 718.61, "vwap": 719.37, "ema9": 719.35, "ema20": 720.89,
        "atr14": 1.13, "adx14": 51.2, "relative_volume": 1.2,
    })
    q5 = IndicatorSnapshot(**{
        **snap.qqq_5m.__dict__, "rsi14": 18.9,
        "close": 718.61, "vwap": 719.39, "ema9": 721.18, "ema20": 724.33,
        "atr14": 1.36, "adx14": 46.6, "relative_volume": 1.2,
    })
    q15 = IndicatorSnapshot(**{
        **q5.__dict__, "interval_minutes": 15, "rsi14": 14.6,
        "ema9": 726.43, "ema20": 728.76, "atr14": 1.70,
    })
    snap = LiveMarketSnapshot(**{
        **snap.__dict__, "qqq_1m": q1, "qqq_2m": q2, "qqq_5m": q5, "qqq_15m": q15,
    })

    blockers = bot._anti_chase_blockers(snap, "PUT", "FAILED_RETEST_CONTINUATION")

    assert not any("higher-timeframe exhaustion veto" in blocker for blocker in blockers)
