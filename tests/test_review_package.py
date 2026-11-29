from __future__ import annotations

import csv
import io
import os
import json
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lmc_agent_trader.review import (
    available_review_dates,
    build_complete_review_package,
    preview_review_range,
    recorded_review_dates,
)
from lmc_agent_trader.storage import Database


def _build_sample_database(tmp_path: Path) -> tuple[Database, int]:
    database = Database(tmp_path / "review.db")
    opened = datetime(2026, 8, 6, 14, 0, tzinfo=timezone.utc)
    trade = database.open_paper_trade(
        side="CALL",
        option_symbol="QQQ  260806C00715000",
        option_description="QQQ 715 Call",
        strike=715.0,
        expiration_date="2026-08-06",
        days_to_expiration=0,
        quantity=2,
        opened_at=opened,
        trading_date_et="2026-08-06",
        trading_week_et="2026-08-03",
        entry_underlying_price=715.10,
        entry_option_price=1.00,
        initial_stop_option_price=0.75,
        target_option_price=0.0,
        entry_reason="EMA Pullback | test entry",
        max_risk_dollars=51.30,
        entry_fee=1.30,
        option_bid=0.98,
        option_ask=1.00,
        quote_at=opened,
        setup_name="EMA_PULLBACK",
        regime_name="TREND_UP",
        regime_confidence=80.0,
        metadata={"fill_model": "ask_to_enter_bid_to_exit"},
    )
    database.record_trade_mark(
        trade.id,
        marked_at=opened,
        phase="ENTRY",
        qqq_price=715.10,
        option_bid=0.98,
        option_ask=1.00,
        qqq_vwap_1m=714.80,
        qqq_ema9_1m=715.00,
        qqq_ema20_1m=714.90,
        premium_stop_price=0.75,
        payload={"defense_score": 8, "defense_level": "HEALTHY", "rsi_1m": 55},
    )
    database.record_trade_mark(
        trade.id,
        marked_at=opened + timedelta(minutes=2),
        phase="MANAGE",
        qqq_price=715.50,
        option_bid=1.20,
        option_ask=1.22,
        qqq_vwap_1m=714.90,
        qqq_ema9_1m=715.20,
        qqq_ema20_1m=715.00,
        premium_stop_price=1.01,
        payload={"defense_score": 12, "defense_level": "HEALTHY", "rsi_1m": 61},
    )
    database.update_open_paper_trade(
        trade.id,
        option_bid=1.20,
        option_ask=1.22,
        quote_at=opened + timedelta(minutes=2),
        current_stop=1.01,
    )
    closed_at = opened + timedelta(minutes=4)
    database.close_paper_trade(
        trade.id,
        closed_at=closed_at,
        exit_underlying_price=715.60,
        exit_option_price=1.15,
        exit_reason="STRUCTURE EXIT",
        exit_fee=1.30,
    )
    database.record_post_exit_quote(
        trade.id, horizon_minutes=5, target_at=closed_at + timedelta(minutes=5),
        captured_at=closed_at + timedelta(minutes=5, seconds=2), qqq_price=716.10,
        option_bid=1.40, option_ask=1.42, quote_at=closed_at + timedelta(minutes=5, seconds=2),
    )

    snapshot = {
        "collected_at": opened.isoformat(),
        "checks": [{"name": "QQQ quote freshness", "passed": True, "critical": True}],
    }
    database.record_opportunity(
        observed_at=opened,
        trading_date_et="2026-08-06",
        market_session="REGULAR",
        qqq_price=715.10,
        decision_state="ENTERED",
        opportunity_side="CALL",
        action="CALL SETUP",
        grade="STRONG CALL",
        confidence=88.0,
        call_alignment=88.0,
        put_alignment=20.0,
        selected_contract="QQQ  260806C00715000",
        selected_setup="EMA_PULLBACK",
        best_setup="EMA_PULLBACK",
        best_setup_state="TRIGGERED",
        best_setup_score=92.0,
        regime_name="TREND_UP",
        regime_confidence=80.0,
        paper_action="ENTERED",
        paper_message="Entered",
        open_trade_id=trade.id,
        opportunity_class="MANAGED_ENTRY",
        shadow_action=None,
        shadow_trade_ids=(),
        reentry_attempt=False,
        app_version="1.8.1",
        active_profile="Custom",
        config_hash="abc123",
        config={"strategy": {"minimum_entry_score": 72}},
        reasons=["trend aligned"],
        blockers=[],
        hard_failures=[],
        setup_assessments=[{"name": "EMA_PULLBACK", "state": "TRIGGERED", "score": 92}],
        indicators={"qqq_1m": {"rsi14": 55}},
        market={"decision_components": {"trend": 90, "execution": 85}},
        gex={"regime": "POSITIVE"},
        option={"call_candidate": {"bid": 0.98, "ask": 1.00, "delta": 0.54, "volume": 1200}},
        snapshot=snapshot,
    )
    database.record_opportunity(
        observed_at=opened + timedelta(minutes=8),
        trading_date_et="2026-08-06",
        market_session="REGULAR",
        qqq_price=715.90,
        decision_state="WATCH",
        opportunity_side="CALL",
        action="WAITING",
        grade="WATCH",
        confidence=60.0,
        call_alignment=60.0,
        put_alignment=30.0,
        selected_contract=None,
        selected_setup=None,
        best_setup="EMA_PULLBACK",
        best_setup_state="ARMED",
        best_setup_score=60.0,
        regime_name="TREND_UP",
        regime_confidence=70.0,
        paper_action="BLOCKED",
        paper_message="Cooldown",
        open_trade_id=None,
        opportunity_class="REJECTED_OR_ARMED",
        shadow_action=None,
        shadow_trade_ids=(),
        reentry_attempt=False,
        app_version="1.8.1",
        active_profile="Custom",
        config_hash="abc123",
        config={"strategy": {"minimum_entry_score": 72}},
        reasons=[],
        blockers=["cooldown"],
        hard_failures=[],
        setup_assessments=[],
        indicators={},
        market={},
        gex={},
        option={},
        snapshot={"collected_at": (opened + timedelta(minutes=8)).isoformat(), "checks": []},
    )
    return database, trade.id


def test_review_package_contains_complete_evidence(tmp_path: Path):
    database, trade_id = _build_sample_database(tmp_path)
    project_root = tmp_path / "app"
    (project_root / "config").mkdir(parents=True)
    (project_root / "config" / "simulation.json").write_text(json.dumps({"contracts_per_trade": 2}))

    result = build_complete_review_package(
        database,
        project_root,
        date(2026, 8, 6),
        date(2026, 8, 6),
    )

    assert result.file_name == "LMC_Analysis_2026-08-06_to_2026-08-06.zip"
    assert result.preview.managed_trades == 1
    with zipfile.ZipFile(io.BytesIO(result.payload)) as archive:
        names = set(archive.namelist())
        root = "LMC_Analysis_2026-08-06_to_2026-08-06"
        required = {
            f"{root}/summary.html",
            f"{root}/01_managed_trades.csv",
            f"{root}/02_trade_evidence_summary.csv",
            f"{root}/03_entry_snapshots.csv",
            f"{root}/05_trade_timeline.csv",
            f"{root}/07_post_exit_analysis.csv",
            f"{root}/08b_managed_compatible_shadow.csv",
            f"{root}/10_qualified_and_rejected_opportunities.csv",
            f"{root}/configurations/used_abc123.json",
            f"{root}/trade_reports/trade_{trade_id}_review.html",
        }
        assert required <= names
        summary = archive.read(f"{root}/summary.html").decode()
        assert "Compact Analysis Package" in summary
        assert "EMA_PULLBACK" in summary
        assert "August 6 2026" in summary
        assert "2026-08-06 → 2026-08-06" not in summary
        evidence = archive.read(f"{root}/02_trade_evidence_summary.csv").decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(evidence)))
        assert rows[0]["trade_id"] == str(trade_id)
        assert rows[0]["entry_opportunity_id"]
        assert float(rows[0]["mfe_dollars"]) > 0
        post_exit = archive.read(f"{root}/07_post_exit_analysis.csv").decode("utf-8-sig")
        post_rows = list(csv.DictReader(io.StringIO(post_exit)))
        assert float(post_rows[0]["option_bid_5m"]) == 1.40
        assert float(post_rows[0]["hypothetical_pnl_5m"]) > float(rows[0]["realized_pnl"])



def test_multi_day_review_package_keeps_trades_from_every_selected_session(tmp_path: Path):
    database, first_trade_id = _build_sample_database(tmp_path)
    second_open = datetime(2026, 8, 7, 14, 15, tzinfo=timezone.utc)
    second = database.open_paper_trade(
        side="PUT",
        option_symbol="QQQ  260807P00710000",
        option_description="QQQ 710 Put",
        strike=710.0,
        expiration_date="2026-08-07",
        days_to_expiration=0,
        quantity=2,
        opened_at=second_open,
        trading_date_et="2026-08-07",
        trading_week_et="2026-08-03",
        entry_underlying_price=711.0,
        entry_option_price=1.20,
        initial_stop_option_price=0.90,
        target_option_price=0.0,
        entry_reason="Level Rejection | multi-day regression",
        max_risk_dollars=61.30,
        entry_fee=1.30,
        option_bid=1.18,
        option_ask=1.20,
        quote_at=second_open,
        setup_name="LEVEL_REJECTION",
        regime_name="TREND_DOWN",
        regime_confidence=78.0,
        metadata={"fill_model": "ask_to_enter_bid_to_exit"},
    )
    database.close_paper_trade(
        second.id,
        closed_at=second_open + timedelta(minutes=6),
        exit_underlying_price=710.2,
        exit_option_price=1.45,
        exit_reason="TEST EXIT",
        exit_fee=1.30,
    )
    database.record_opportunity(
        observed_at=second_open,
        trading_date_et="2026-08-07",
        market_session="REGULAR",
        qqq_price=711.0,
        decision_state="ENTERED",
        opportunity_side="PUT",
        action="PUT SETUP",
        grade="STRONG PUT",
        confidence=85.0,
        call_alignment=20.0,
        put_alignment=85.0,
        selected_contract="QQQ  260807P00710000",
        selected_setup="LEVEL_REJECTION",
        best_setup="LEVEL_REJECTION",
        best_setup_state="TRIGGERED",
        best_setup_score=90.0,
        regime_name="TREND_DOWN",
        regime_confidence=78.0,
        paper_action="ENTERED",
        paper_message="Entered",
        open_trade_id=second.id,
        opportunity_class="MANAGED_ENTRY",
        shadow_action=None,
        shadow_trade_ids=(),
        reentry_attempt=False,
        app_version="1.8.12.2",
        active_profile="Custom",
        config_hash="multi-day",
        config={},
        reasons=["multi-day test"],
        blockers=[],
        hard_failures=[],
        setup_assessments=[],
        indicators={},
        market={},
        gex={},
        option={},
        snapshot={"collected_at": second_open.isoformat(), "checks": []},
    )

    project_root = tmp_path / "app"
    (project_root / "config").mkdir(parents=True)
    (project_root / "config" / "simulation.json").write_text("{}")
    result = build_complete_review_package(database, project_root, date(2026, 8, 6), date(2026, 8, 7))

    assert result.preview.managed_trades == 2
    assert result.preview.trading_sessions == 2
    with zipfile.ZipFile(io.BytesIO(result.payload)) as archive:
        root = "LMC_Analysis_2026-08-06_to_2026-08-07"
        rows = list(csv.DictReader(io.StringIO(archive.read(f"{root}/01_managed_trades.csv").decode("utf-8-sig"))))
        assert [row["trading_date_et"] for row in rows] == ["2026-08-06", "2026-08-07"]
        evidence = list(csv.DictReader(io.StringIO(archive.read(f"{root}/02_trade_evidence_summary.csv").decode("utf-8-sig"))))
        assert {int(row["trade_id"]) for row in evidence} == {first_trade_id, second.id}

def test_review_date_helpers_and_preview(tmp_path: Path):
    database, _ = _build_sample_database(tmp_path)
    assert available_review_dates(database) == (date(2026, 8, 6), date(2026, 8, 6))
    assert recorded_review_dates(database) == [date(2026, 8, 6)]
    preview = preview_review_range(database, date(2026, 8, 6), date(2026, 8, 6))
    assert preview.managed_trades == 1
    assert preview.significant_opportunities == 2



def test_compact_package_excludes_repeated_large_blobs_and_samples_rows(tmp_path: Path):
    database, _ = _build_sample_database(tmp_path)
    project_root = tmp_path / "app"
    (project_root / "config").mkdir(parents=True)
    (project_root / "config" / "simulation.json").write_text("{}")
    opened = datetime(2026, 8, 6, 14, 0, tzinfo=timezone.utc)

    # These fields reproduce the actual bloat source: full snapshot/config JSON repeated
    # every engine cycle. The compact package must never export them row-by-row.
    for index in range(60):
        unique_blob = os.urandom(16 * 1024).hex()
        observed = opened + timedelta(seconds=index)
        database.record_opportunity(
            observed_at=observed,
            trading_date_et="2026-08-06",
            market_session="REGULAR",
            qqq_price=715.0 + index / 1000,
            decision_state="BLOCKED",
            opportunity_side="CALL",
            action="WAITING",
            grade="WATCH",
            confidence=60.0,
            call_alignment=60.0,
            put_alignment=30.0,
            selected_contract=None,
            selected_setup=None,
            best_setup="EMA_PULLBACK",
            best_setup_state="ARMED",
            best_setup_score=60.0,
            regime_name="TREND_UP",
            regime_confidence=70.0,
            paper_action="BLOCKED",
            paper_message="Cooldown",
            open_trade_id=None,
            opportunity_class="REJECTED_OR_ARMED",
            shadow_action=None,
            shadow_trade_ids=(),
            reentry_attempt=False,
            app_version="1.8.1",
            active_profile="Custom",
            config_hash="large-config",
            config={"large_blob": unique_blob},
            reasons=[],
            blockers=["cooldown"],
            hard_failures=[],
            setup_assessments=[{"name": "EMA_PULLBACK", "state": "ARMED", "score": 60}],
            indicators={"qqq_1m": {"rsi14": 55}},
            market={"decision_components": {"trend": 70}},
            gex={"regime": "POSITIVE"},
            option={},
            snapshot={"large_blob": unique_blob},
        )

    snapshot_rows = []
    for index in range(60):
        unique_blob = os.urandom(16 * 1024).hex()
        stamp = opened + timedelta(seconds=index)
        snapshot_rows.append((
            stamp.isoformat(), "REGULAR", 1, 715.0 + index / 1000,
            714.8, 715.0, 714.9, 18.0, 40,
            json.dumps({"checks": [], "large_blob": unique_blob}),
        ))
    with database._connect() as connection:
        connection.executemany(
            """INSERT INTO market_snapshots (
            collected_at, market_session, ready_for_analysis, qqq_price,
            qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m, vix_price,
            option_contract_count, snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            snapshot_rows,
        )

    result = build_complete_review_package(
        database, project_root, date(2026, 8, 6), date(2026, 8, 6)
    )
    assert len(result.payload) < 2 * 1024 * 1024

    with zipfile.ZipFile(io.BytesIO(result.payload)) as archive:
        root = "LMC_Analysis_2026-08-06_to_2026-08-06"
        for filename in (
            "04_trade_decision_windows.csv",
            "10_qualified_and_rejected_opportunities.csv",
            "14_market_snapshots.csv",
        ):
            content = archive.read(f"{root}/{filename}").decode("utf-8-sig")
            header = next(csv.reader(io.StringIO(content)))
            assert "snapshot_json" not in header
            assert "config_json" not in header

        decision_rows = list(csv.DictReader(io.StringIO(
            archive.read(f"{root}/04_trade_decision_windows.csv").decode("utf-8-sig")
        )))
        opportunity_rows = list(csv.DictReader(io.StringIO(
            archive.read(f"{root}/10_qualified_and_rejected_opportunities.csv").decode("utf-8-sig")
        )))
        market_rows = list(csv.DictReader(io.StringIO(
            archive.read(f"{root}/14_market_snapshots.csv").decode("utf-8-sig")
        )))
        assert len(decision_rows) < 20
        assert len(opportunity_rows) < 20
        assert len(market_rows) < 20


def test_managed_compatible_shadow_keeps_raw_unlimited_but_stops_after_green_day_failures():
    from lmc_agent_trader.review.package import _managed_compatible_shadow_rows

    base = datetime(2026, 8, 13, 13, 45, tzinfo=timezone.utc)
    def row(trade_id, open_minute, close_minute, pnl):
        return {
            "id": trade_id,
            "status": "CLOSED",
            "trading_date_et": "2026-08-13",
            "opened_at": (base + timedelta(minutes=open_minute)).isoformat(),
            "closed_at": (base + timedelta(minutes=close_minute)).isoformat(),
            "entry_option_price": 2.00,
            "initial_stop_option_price": 1.50,
            "quantity": 2,
            "entry_fee": 1.30,
            "realized_pnl": pnl,
        }
    raw = [
        row(1, 0, 45, 800.0),
        row(2, 1, 45, 700.0),  # overlaps the monster winner
        row(3, 51, 55, -100.0),
        row(4, 61, 65, -100.0),
        row(5, 71, 75, 50.0),   # small win does not make a new P&L high
        row(6, 81, 85, -100.0), # third loss since high-water mark
        row(7, 91, 95, 100.0),  # should now be blocked
    ]
    risk = {
        "max_trades_per_day": 25,
        "max_consecutive_losses": 10,
        "consecutive_loss_shutdown_enabled": True,
        "max_daily_loss_dollars": 1000.0,
        "green_day_protection_enabled": True,
        "green_day_activation_pnl_dollars": 300.0,
        "green_day_activation_single_trade_r": 3.0,
        "green_day_max_losses_since_peak": 3,
        "green_day_min_peak_pnl_for_giveback": 300.0,
        "green_day_max_peak_giveback_fraction": 0.50,
    }
    simulation = {"minimum_minutes_between_trades": 5, "managed_daily_trade_limit": 25}
    derived = _managed_compatible_shadow_rows(raw, risk, simulation)
    selected_ids = [r["id"] for r in derived if r["managed_compatible_selected"]]
    assert selected_ids == [1, 3, 4, 5, 6]
    assert derived[1]["managed_compatible_reason"] == "One-position/cooldown compatibility block"
    assert "Green Day Protection" in derived[-1]["managed_compatible_reason"]


def test_review_center_custom_dates_do_not_force_full_app_rerun() -> None:
    """Date widgets inside the fragment must keep their own Session State intact."""
    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text()
    start = app_source.index("def _render_review_center()")
    end = app_source.index("def _render_trade_review(", start)
    review_center_source = app_source[start:end]
    assert "_request_review_center_full_rerun" not in review_center_source
    assert "_apply_review_center_full_rerun_if_requested" not in review_center_source
    assert "on_change=" not in review_center_source
