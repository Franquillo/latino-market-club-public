from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from lmc_agent_trader.storage import Database


def test_database_connection_recreates_missing_parent_directory(tmp_path: Path):
    database_path = tmp_path / "nested" / "paper.db"
    database = Database(database_path)
    shutil.rmtree(database_path.parent)

    with database._connect() as connection:
        assert connection.execute("SELECT 1").fetchone()[0] == 1

    assert database_path.parent.is_dir()


def test_database_context_manager_closes_connection(tmp_path: Path):
    database = Database(tmp_path / "paper.db")

    with database._connect() as connection:
        assert connection.execute("SELECT 1").fetchone()[0] == 1

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        connection.execute("SELECT 1")


def test_recent_closed_option_stays_monitored_until_post_exit_horizons_are_complete(tmp_path: Path):
    from datetime import datetime, timedelta, timezone

    database = Database(tmp_path / "monitor.db")
    opened = datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc)
    trade = database.open_paper_trade(
        side="CALL",
        option_symbol="QQQ   260807C00720000",
        option_description="QQQ Aug 7 720 Call",
        strike=720.0,
        expiration_date="2026-08-07",
        days_to_expiration=0,
        quantity=2,
        opened_at=opened,
        trading_date_et="2026-08-07",
        trading_week_et="2026-08-03",
        entry_underlying_price=720.0,
        entry_option_price=2.00,
        initial_stop_option_price=1.50,
        target_option_price=0.0,
        entry_reason="test",
        max_risk_dollars=102.60,
        entry_fee=1.30,
        option_bid=1.95,
        option_ask=2.00,
        quote_at=opened,
    )
    closed_at = opened + timedelta(minutes=1)
    database.close_paper_trade(
        trade.id,
        closed_at=closed_at,
        exit_underlying_price=720.1,
        exit_option_price=1.90,
        exit_reason="test",
        exit_fee=1.30,
    )

    now = closed_at + timedelta(minutes=6)
    assert database.post_exit_option_symbols_to_monitor(
        now=now, horizons_minutes=[5, 10, 15], tolerance_seconds=90
    ) == {trade.option_symbol}

    for horizon in (5, 10, 15):
        target = closed_at + timedelta(minutes=horizon)
        database.record_post_exit_quote(
            trade.id,
            horizon_minutes=horizon,
            target_at=target,
            captured_at=target,
            qqq_price=720.0,
            option_bid=2.10,
            option_ask=2.15,
            quote_at=target,
        )
    assert database.post_exit_option_symbols_to_monitor(
        now=now, horizons_minutes=[5, 10, 15], tolerance_seconds=90
    ) == set()
