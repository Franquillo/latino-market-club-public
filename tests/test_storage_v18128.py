from __future__ import annotations

import json
import zlib
from datetime import datetime, timezone
from pathlib import Path

from lmc_agent_trader.storage import Database
from lmc_agent_trader.storage.v18128_storage_policy import _unpack


def test_v18128_schema_has_compact_payload_columns(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    with db._connect() as connection:
        market = {row[1] for row in connection.execute("PRAGMA table_info(market_snapshots)")}
        opp = {row[1] for row in connection.execute("PRAGMA table_info(opportunity_records)")}
    assert "snapshot_zlib" in market
    assert {
        "market_snapshot_id", "gex_zlib", "config_zlib", "market_zlib",
        "indicators_zlib", "setups_zlib", "option_zlib",
    } <= opp


def test_v18128_opportunity_does_not_repeat_large_payloads(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    stamp = datetime(2026, 9, 25, 14, 30, tzinfo=timezone.utc)
    snapshot = {"collected_at": stamp.isoformat(), "large": "x" * 100_000}
    with db._connect() as connection:
        cursor = connection.execute(
            """INSERT INTO market_snapshots (
                collected_at, market_session, ready_for_analysis, qqq_price,
                qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m, vix_price,
                option_contract_count, snapshot_json, snapshot_zlib
            ) VALUES (?, 'REGULAR', 1, 600, 599, 600, 599.5, 18, 40, '{}', ?)""",
            (stamp.isoformat(), zlib.compress(json.dumps(snapshot).encode())),
        )
        snapshot_id = int(cursor.lastrowid)

    oid = db.record_opportunity(
        observed_at=stamp, trading_date_et="2026-09-25", market_session="REGULAR",
        qqq_price=600.0, decision_state="WAIT", opportunity_side="CALL",
        action="WAITING", grade="WATCH", confidence=50.0, call_alignment=50.0,
        put_alignment=40.0, selected_contract=None, selected_setup=None,
        best_setup=None, best_setup_state=None, best_setup_score=0.0,
        regime_name="RANGE", regime_confidence=50.0, paper_action=None,
        paper_message=None, open_trade_id=None, active_profile="Custom",
        config_hash="cfg", config={"blob": "c" * 10_000}, reasons=[], blockers=[],
        hard_failures=[], setup_assessments=[{"name": "TEST"}],
        indicators={"rsi": 55}, market={"trend": "UP"},
        gex={"blob": "g" * 50_000}, option={"bid": 1.2}, snapshot=snapshot,
    )
    with db._connect() as connection:
        row = connection.execute(
            "SELECT snapshot_json,gex_json,config_json,market_json,indicators_json,"
            "setup_assessments_json,option_json,market_snapshot_id,gex_zlib,config_zlib "
            "FROM opportunity_records WHERE id=?", (oid,)
        ).fetchone()
    assert row[0:7] == ("{}", "{}", "{}", "{}", "{}", "[]", "{}")
    assert row[7] == snapshot_id
    assert json.loads(_unpack(row[8]))["blob"].startswith("g")
    assert json.loads(_unpack(row[9]))["blob"].startswith("c")

    detail = db.opportunity_detail(oid)
    assert json.loads(detail["snapshot_json"])["large"].startswith("x")
    assert json.loads(detail["gex_json"])["blob"].startswith("g")
    assert json.loads(detail["config_json"])["blob"].startswith("c")
    assert json.loads(detail["market_json"])["trend"] == "UP"
    assert json.loads(detail["indicators_json"])["rsi"] == 55
    assert json.loads(detail["setup_assessments_json"])[0]["name"] == "TEST"
    assert json.loads(detail["option_json"])["bid"] == 1.2
