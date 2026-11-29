from datetime import datetime, timedelta, timezone

import pandas as pd

from lmc_agent_trader.data.indicators import calculate_indicators, resample_candles
from lmc_agent_trader.models import (
    AgentDecision,
    DataQualityCheck,
    DefenseAssessment,
    IndicatorSnapshot,
    LiveMarketSnapshot,
    MarketStructureSnapshot,
    PaperTrade,
    QuoteSnapshot,
)
from lmc_agent_trader.strategy.defense import defense_stop_price, evaluate_trade_defense
from lmc_agent_trader.strategy.entry_setups import evaluate_entry_setups, select_triggered_setup
from lmc_agent_trader.strategy.regime import classify_market_regime

NOW = datetime(2026, 8, 4, 14, 30, tzinfo=timezone.utc)


def ind(symbol: str, interval: int, bullish: bool = True, *, rsi: float = 50.0, adx: float = 26.0, rvol: float = 1.2):
    if bullish:
        close, vwap, ema9, ema20, slope = 101.0, 100.5, 100.9, 100.6, 0.15
    else:
        close, vwap, ema9, ema20, slope = 99.0, 99.5, 99.1, 99.4, -0.15
    return IndicatorSnapshot(
        symbol=symbol,
        interval_minutes=interval,
        timestamp=NOW,
        close=close,
        vwap=vwap,
        ema9=ema9,
        ema20=ema20,
        atr14=0.5,
        relative_volume=rvol,
        candle_count=100,
        adx14=adx,
        atr_expansion=1.05,
        last_high=close + 0.1,
        last_low=close - 0.1,
        rsi14=rsi,
        ema9_slope=slope,
        ema20_slope=slope / 2,
    )


def snapshot(*, bullish: bool = True, rsi2: float = 38.0, rsi5: float = 45.0, adx: float = 26.0, rvol: float = 1.2):
    q1 = ind("QQQ", 1, bullish, rsi=48 if bullish else 52, adx=adx, rvol=rvol)
    q2 = ind("QQQ", 2, bullish, rsi=rsi2, adx=adx, rvol=rvol)
    q5 = ind("QQQ", 5, bullish, rsi=rsi5, adx=adx, rvol=rvol)
    q15 = ind("QQQ", 15, bullish, rsi=55 if bullish else 45, adx=adx, rvol=rvol)
    price = 101.0 if bullish else 99.0
    return LiveMarketSnapshot(
        collected_at=NOW,
        market_session="REGULAR",
        qqq_quote=QuoteSnapshot("QQQ", price, price - .01, price + .01, NOW),
        vix_quote=QuoteSnapshot("$VIX", 15.0, 14.99, 15.01, NOW, net_change_percent=-0.5 if bullish else 2.5),
        qqq_1m=q1,
        qqq_2m=q2,
        qqq_5m=q5,
        qqq_15m=q15,
        spy_5m=ind("SPY", 5, bullish),
        dia_5m=ind("DIA", 5, bullish),
        iwm_5m=ind("IWM", 5, bullish),
        option_chain_underlying_price=price,
        option_contract_count=100,
        checks=(DataQualityCheck("ok", True, "ok"),),
        session_open=NOW - timedelta(minutes=90),
        session_close=NOW + timedelta(hours=5),
    )


def decision(side: str = "CALL"):
    return AgentDecision(
        timestamp=NOW,
        action=f"{side} SETUP",
        confidence=90,
        bias="BULLISH" if side == "CALL" else "BEARISH",
        reasons=("aligned",),
        blockers=(),
        grade=f"STRONG {side}",
        hard_rules_passed=True,
    )


def trade(side: str = "CALL"):
    return PaperTrade(
        id=1, status="OPEN", side=side, option_symbol="TEST", option_description="Test", strike=100,
        expiration_date="2026-08-04", days_to_expiration=0, quantity=2, opened_at=NOW - timedelta(minutes=15),
        closed_at=None, trading_date_et="2026-08-04", trading_week_et="2026-08-03",
        entry_underlying_price=100, exit_underlying_price=None, entry_option_price=2.0,
        exit_option_price=None, initial_stop_option_price=1.5, current_stop_option_price=2.0,
        target_option_price=0, highest_option_bid=3.0, lowest_option_bid=1.8, moved_to_breakeven=True,
        entry_reason="test", exit_reason=None, realized_pnl=None, max_risk_dollars=100, entry_fee=1.3,
        exit_fee=None, last_option_bid=2.8, last_option_ask=2.85, last_quote_at=NOW,
    )


def test_resample_one_minute_candles_to_two_minute_bars():
    rows = []
    for i in range(20):
        rows.append({
            "datetime": NOW - timedelta(minutes=20-i), "open": 100+i*.01, "high": 100.2+i*.01,
            "low": 99.8+i*.01, "close": 100.1+i*.01, "volume": 100+i,
        })
    frame = pd.DataFrame(rows)
    output = resample_candles(frame, 2)
    assert 9 <= len(output) <= 11
    assert output.iloc[0]["high"] >= output.iloc[0]["open"]


def test_resample_drops_incomplete_live_bucket():
    start = NOW.replace(minute=0)
    rows = []
    for i in range(5):
        rows.append({
            "datetime": start + timedelta(minutes=i), "open": 100+i*.01, "high": 100.2+i*.01,
            "low": 99.8+i*.01, "close": 100.1+i*.01, "volume": 100+i,
        })
    output = resample_candles(pd.DataFrame(rows), 2)
    assert len(output) == 2
    assert output["datetime"].max() == start + timedelta(minutes=2)


def test_indicator_snapshot_calculates_rsi_and_slopes():
    rows = []
    for i in range(40):
        rows.append({
            "datetime": NOW - timedelta(minutes=40-i), "open": 100+i*.05, "high": 100.1+i*.05,
            "low": 99.9+i*.05, "close": 100.05+i*.05, "volume": 1000+i,
        })
    result = calculate_indicators("QQQ", 1, pd.DataFrame(rows))
    assert result.rsi14 is not None and result.rsi14 > 50
    assert result.ema9_slope is not None and result.ema9_slope > 0


def test_regime_engine_recognizes_trend_up():
    result = classify_market_regime(snapshot())
    assert result.name == "TREND_UP"
    assert "EMA_PULLBACK" in result.allowed_setups
    assert result.confidence >= 70


def test_regime_engine_recognizes_range():
    snap = snapshot(adx=12, rvol=.6)
    q5 = IndicatorSnapshot(**{**snap.qqq_5m.__dict__, "ema9": 100.01, "ema20": 100.0, "close": 100.02, "vwap": 100.0})
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_5m": q5})
    result = classify_market_regime(snap)
    assert result.name == "RANGE"
    assert result.allowed_setups == ("VWAP_RECLAIM", "LEVEL_REJECTION")


def test_ema_pullback_uses_2m_5m_rsi_and_1m_reclaim():
    snap = snapshot(rsi2=32, rsi5=43)
    history = [{
        "qqq_quote": {"price": 100.7},
        "qqq_1m": {"ema9": 100.8, "last_high": 100.95, "last_low": 100.6},
        "collected_at": (NOW - timedelta(minutes=1)).isoformat(),
    }]
    regime = classify_market_regime(snap)
    setups = evaluate_entry_setups(
        snap, decision(), regime, history,
        strategy_config={"entry_setups": {"EMA_PULLBACK": True, "VWAP_RECLAIM": False, "BREAKOUT_RETEST": False}},
        simulation_config={"trend_follow_entry_enabled": False, "pullback_ema_tolerance_percent": 0.20},
    )
    selected = select_triggered_setup(setups)
    assert selected is not None
    assert selected.name == "EMA_PULLBACK"
    assert "Momentum" in selected.display_name
    assert "RSI" in selected.trigger_detail



def test_chart_trend_follow_triggers_when_1m_and_2m_align_while_5m_ema_lags():
    snap = snapshot(rsi2=73, rsi5=78, adx=30.6, rvol=1.28)
    lagging_5m = IndicatorSnapshot(**{
        **snap.qqq_5m.__dict__,
        "close": 101.0,
        "vwap": 99.0,
        "ema9": 100.6,
        "ema20": 100.9,
        "atr_expansion": 1.50,
    })
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_5m": lagging_5m})
    regime = classify_market_regime(snap)
    setups = evaluate_entry_setups(
        snap, decision(), regime, [],
        strategy_config={"entry_setups": {
            "EMA_PULLBACK": False, "VWAP_RECLAIM": False, "BREAKOUT_RETEST": False,
            "FAILED_RETEST_CONTINUATION": False, "OPENING_RANGE_RETEST": False,
            "SQUEEZE_RELEASE": False, "LEVEL_REJECTION": False,
        }},
        simulation_config={
            "trend_follow_entry_enabled": True,
            "trend_follow_min_aligned_timeframes": 2,
        },
    )
    selected = select_triggered_setup(setups)
    assert selected is not None
    assert selected.name == "TREND_FOLLOW"
    assert selected.state == "TRIGGERED"
    assert "2m primary execution" in selected.reason


def test_chart_trend_follow_waits_when_only_one_execution_timeframe_aligns():
    snap = snapshot()
    q2 = IndicatorSnapshot(**{**snap.qqq_2m.__dict__, "close": 99.0, "vwap": 99.5, "ema9": 99.1, "ema20": 99.4})
    q5 = IndicatorSnapshot(**{**snap.qqq_5m.__dict__, "close": 99.0, "vwap": 99.5, "ema9": 99.1, "ema20": 99.4})
    snap = LiveMarketSnapshot(**{**snap.__dict__, "qqq_2m": q2, "qqq_5m": q5})
    setups = evaluate_entry_setups(
        snap, decision(), classify_market_regime(snap), [],
        strategy_config={"entry_setups": {}},
        simulation_config={"trend_follow_entry_enabled": True, "trend_follow_min_aligned_timeframes": 2},
    )
    trend = next(item for item in setups if item.name == "TREND_FOLLOW")
    assert trend.state == "ARMED"
    assert "2 aligned execution timeframes" in trend.waiting_for

def test_defense_engine_scores_multitimeframe_trend_change():
    snap = snapshot(bullish=False, rsi2=58, rsi5=55)
    snap = LiveMarketSnapshot(**{
        **snap.__dict__,
        "qqq_1m_structure": MarketStructureSnapshot("QQQ", 1, NOW, NOW-timedelta(minutes=1), 99, latest_lower_high=99.5),
        "qqq_2m_structure": MarketStructureSnapshot("QQQ", 2, NOW, NOW-timedelta(minutes=2), 99, latest_lower_high=99.7),
    })
    history = [{"qqq_1m": {"rsi14": 60}, "qqq_2m": {"rsi14": 65}, "qqq_5m": {"rsi14": 62}}]
    result = evaluate_trade_defense(
        trade("CALL"), snap, history,
        config={"defense_engine_enabled": True, "defense_exit_enabled": True, "minimum_aligned_markets": 3},
        current_option_bid=2.7,
    )
    assert result.score >= 65
    assert result.level in {"PROTECT", "EXIT"}
    assert any("2m" in signal for signal in result.signals)


def test_defense_stop_only_ratchets_up():
    assessment = DefenseAssessment(65, "PROTECT", "protect", minimum_lock_r=1.0)
    assert defense_stop_price(trade(), assessment) == 2.5
    lower = DefenseAssessment(25, "CAUTION", "caution", minimum_lock_r=0.0)
    assert defense_stop_price(PaperTrade(**{**trade().__dict__, "current_stop_option_price": 2.6}), lower) == 2.6


def test_defense_ignores_structure_pivots_that_predate_entry():
    snap = snapshot(bullish=True, rsi2=50, rsi5=55)
    old = NOW - timedelta(minutes=30)
    snap = LiveMarketSnapshot(**{
        **snap.__dict__,
        "qqq_1m_structure": MarketStructureSnapshot("QQQ", 1, NOW, NOW-timedelta(minutes=1), 101, latest_lower_high=100.5, latest_lower_high_at=old),
        "qqq_2m_structure": MarketStructureSnapshot("QQQ", 2, NOW, NOW-timedelta(minutes=2), 101, latest_lower_high=100.7, latest_lower_high_at=old),
    })
    result = evaluate_trade_defense(
        trade("CALL"), snap, [],
        config={"defense_engine_enabled": True, "defense_exit_enabled": True, "minimum_aligned_markets": 3},
        current_option_bid=2.8,
    )
    assert not any("lower high" in signal.lower() for signal in result.signals)


def test_defense_lock_never_exceeds_current_executable_bid():
    snap = snapshot(bullish=False, rsi2=58, rsi5=55)
    history = [{"qqq_1m": {"rsi14": 60}, "qqq_2m": {"rsi14": 65}, "qqq_5m": {"rsi14": 62}}]
    result = evaluate_trade_defense(
        trade("CALL"), snap, history,
        config={
            "defense_engine_enabled": True,
            "defense_exit_enabled": False,
            "defense_exit_score": 101,
            "defense_protect_score": 60,
            "defense_current_bid_buffer_r": 0.10,
            "minimum_aligned_markets": 3,
        },
        current_option_bid=2.20,
    )
    # Current progress is +0.40R; the configured buffer caps a new lock at +0.30R.
    assert result.minimum_lock_r is not None
    assert result.minimum_lock_r <= 0.30
