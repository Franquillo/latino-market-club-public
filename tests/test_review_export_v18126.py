from __future__ import annotations

import io
import json
import zipfile
from datetime import date

from lmc_agent_trader.review.v18126_export_policy import (
    _load_review_data_fast,
    build_complete_review_package,
)
from lmc_agent_trader.storage import Database


def test_review_reporting_indexes_are_installed(tmp_path):
    database = Database(tmp_path / "agent.db")
    expected = {
        "idx_strategy_signals_created_at",
        "idx_risk_decisions_created_at",
        "idx_agent_decisions_created_at",
        "idx_market_snapshots_collected_at",
        "idx_paper_events_created_at",
        "idx_shadow_events_created_at",
    }
    with database._connect() as connection:
        actual = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
    assert expected <= actual


def test_fast_review_loader_bounds_risk_decisions_to_selected_range(tmp_path):
    database = Database(tmp_path / "agent.db")
    with database._connect() as connection:
        connection.execute(
            "INSERT INTO risk_decisions (created_at, approved, reasons_json) VALUES (?, ?, ?)",
            ("2026-01-01 15:00:00", 0, '["old"]'),
        )
        connection.execute(
            "INSERT INTO risk_decisions (created_at, approved, reasons_json) VALUES (?, ?, ?)",
            ("2026-09-25 15:00:00", 1, '["current"]'),
        )

    data = _load_review_data_fast(database, date(2026, 9, 25), date(2026, 9, 25))
    assert len(data["risk_decisions"]) == 1
    assert json.loads(data["risk_decisions"][0]["reasons_json"]) == ["current"]


def test_v18126_package_contains_export_timings(tmp_path):
    project_root = tmp_path / "project"
    (project_root / "config").mkdir(parents=True)
    (project_root / "config" / "risk.json").write_text("{}")
    (project_root / "config" / "simulation.json").write_text("{}")
    database = Database(project_root / "data" / "agent.db")

    result = build_complete_review_package(
        database,
        project_root,
        date(2026, 9, 25),
        date(2026, 9, 25),
    )

    with zipfile.ZipFile(io.BytesIO(result.payload)) as archive:
        names = archive.namelist()
        timings_name = next(name for name in names if name.endswith("/export_timings.json"))
        timings = json.loads(archive.read(timings_name))
    assert timings["compression_level"] == 6
    assert "load_database" in timings
    assert "derive_evidence" in timings
