from datetime import datetime, timedelta, timezone

from lmc_agent_trader.storage import Database


def _record(db: Database, when: datetime, price: float, *, state: str = "REJECTED", side: str = "CALL") -> int:
    return db.record_opportunity(
        observed_at=when,
        trading_date_et="2026-08-05",
        market_session="REGULAR",
        qqq_price=price,
        decision_state=state,
        opportunity_side=side,
        action="HOLD",
        grade="WATCH",
        confidence=68.0,
        call_alignment=68.0,
        put_alignment=42.0,
        selected_contract=None,
        selected_setup=None,
        best_setup="EMA_PULLBACK",
        best_setup_state="ARMED",
        best_setup_score=76.0,
        regime_name="TREND_UP",
        regime_confidence=82.0,
        paper_action="FLAT",
        paper_message="Waiting for reclaim",
        open_trade_id=None,
        app_version="1.2.1",
        active_profile="Baseline",
        config_hash="abc123",
        config={"strategy": {"minimum_entry_score": 72}},
        reasons=["bullish structure"],
        blockers=["waiting for 1m reclaim"],
        hard_failures=[],
        setup_assessments=[{"name": "EMA_PULLBACK", "state": "ARMED"}],
        indicators={"qqq_2m": {"rsi14": 31.0}},
        market={"bullish_market_count": 4},
        gex={"regime": "POSITIVE"},
        option={"call_candidate": None},
        snapshot={"collected_at": when.isoformat()},
    )


def test_opportunity_outcomes_are_labeled_after_horizon(tmp_path):
    db = Database(tmp_path / "research.db")
    start = datetime(2026, 8, 5, 14, 0, tzinfo=timezone.utc)
    opportunity_id = _record(db, start, 100.0)
    _record(db, start + timedelta(minutes=1), 100.1, state="PAUSED")
    _record(db, start + timedelta(minutes=2), 99.9, state="PAUSED")
    _record(db, start + timedelta(minutes=5), 100.4, state="PAUSED")

    updates = db.update_opportunity_outcomes(start + timedelta(minutes=5))
    assert updates >= 1
    detail = db.opportunity_detail(opportunity_id)
    assert detail is not None
    assert detail["future_return_5m"] == 0.4
    assert detail["future_mfe_5m"] == 0.4
    assert detail["future_mae_5m"] == -0.1
    assert detail["future_return_10m"] is None


def test_put_outcomes_are_directionally_normalized(tmp_path):
    db = Database(tmp_path / "research.db")
    start = datetime(2026, 8, 5, 14, 0, tzinfo=timezone.utc)
    opportunity_id = _record(db, start, 100.0, side="PUT")
    _record(db, start + timedelta(minutes=2), 100.2, state="PAUSED", side="PUT")
    _record(db, start + timedelta(minutes=5), 99.5, state="PAUSED", side="PUT")

    db.update_opportunity_outcomes(start + timedelta(minutes=5))
    detail = db.opportunity_detail(opportunity_id)
    assert detail is not None
    assert detail["future_return_5m"] == 0.5
    assert detail["future_mfe_5m"] == 0.5
    assert detail["future_mae_5m"] == -0.2


def test_missed_opportunity_filter_finds_rejected_favorable_moves(tmp_path):
    db = Database(tmp_path / "research.db")
    start = datetime(2026, 8, 5, 14, 0, tzinfo=timezone.utc)
    opportunity_id = _record(db, start, 100.0)
    _record(db, start + timedelta(minutes=5), 100.35, state="PAUSED")
    db.update_opportunity_outcomes(start + timedelta(minutes=5))

    rows = db.missed_opportunities(
        "2026-08-05", horizon_minutes=5, minimum_mfe_percent=0.20
    )
    assert [row["id"] for row in rows] == [opportunity_id]
    assert rows[0]["future_mfe"] == 0.35


def test_research_cycle_records_complete_decision_context(tmp_path):
    from lmc_agent_trader.models import (
        AgentDecision,
        DataQualityCheck,
        IndicatorSnapshot,
        LiveMarketSnapshot,
        PaperEngineResult,
        QuoteSnapshot,
    )
    from lmc_agent_trader.research import record_research_cycle

    db = Database(tmp_path / "research.db")
    now = datetime(2026, 8, 5, 14, 0, tzinfo=timezone.utc)

    def indicator(symbol: str, interval: int) -> IndicatorSnapshot:
        return IndicatorSnapshot(
            symbol=symbol,
            interval_minutes=interval,
            timestamp=now,
            close=100.0,
            vwap=100.1,
            ema9=100.0,
            ema20=100.05,
            atr14=0.4,
            relative_volume=0.9,
            candle_count=100,
            adx14=18.0,
            atr_expansion=0.8,
            rsi14=48.0,
        )

    snapshot = LiveMarketSnapshot(
        collected_at=now,
        market_session="REGULAR",
        qqq_quote=QuoteSnapshot("QQQ", 100.0, 99.99, 100.01, now),
        vix_quote=QuoteSnapshot("$VIX", 16.0, 15.99, 16.01, now, net_change_percent=0.2),
        qqq_1m=indicator("QQQ", 1),
        qqq_2m=indicator("QQQ", 2),
        qqq_5m=indicator("QQQ", 5),
        qqq_15m=indicator("QQQ", 15),
        spy_5m=indicator("SPY", 5),
        dia_5m=indicator("DIA", 5),
        iwm_5m=indicator("IWM", 5),
        option_chain_underlying_price=100.0,
        option_contract_count=0,
        checks=(DataQualityCheck("ok", True, "ok"),),
    )
    decision = AgentDecision(
        timestamp=now,
        action="HOLD",
        confidence=58.0,
        bias="MIXED",
        reasons=("No qualified trigger",),
        blockers=("Trend not aligned",),
        call_alignment=58.0,
        put_alignment=55.0,
        grade="HOLD",
        hard_rules_passed=False,
        hard_failures=("QQQ 5m trend",),
    )
    result = PaperEngineResult(now, "FLAT", "No entry")
    db.record_market_snapshot(snapshot)
    opportunity_id = record_research_cycle(
        db,
        snapshot,
        decision,
        result,
        strategy_config={"entry_setups": {}},
        simulation_config={"entry_library_enabled": True},
    )
    detail = db.opportunity_detail(opportunity_id)
    assert detail is not None
    assert detail["decision_state"] == "REJECTED"
    assert detail["regime_name"]
    assert "qqq_1m" in detail["indicators_json"]
    assert "EMA_PULLBACK" in detail["setup_assessments_json"]
