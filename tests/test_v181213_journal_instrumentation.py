from datetime import datetime, timezone
from pathlib import Path

from lmc_agent_trader.models import AgentDecision, RiskDecision
from lmc_agent_trader.storage.database import Database


def test_risk_decision_is_persisted_with_event_time(tmp_path):
    db = Database(tmp_path / "journal.db")
    at = datetime(2026, 9, 25, 14, 30, tzinfo=timezone.utc)
    db.record_risk_decision(RiskDecision(True, ()), created_at=at)
    with db._connect() as connection:
        row = connection.execute("SELECT created_at, approved, reasons_json FROM risk_decisions").fetchone()
    assert row == (at.isoformat(), 1, "[]")


def test_realtime_path_records_agent_signal():
    text = Path("src/lmc_agent_trader/realtime/service.py").read_text()
    assert "self.database.record_agent_signal(decision, snapshot)" in text


def test_managed_entry_path_records_risk_decision():
    text = Path("src/lmc_agent_trader/simulation/paper_engine.py").read_text()
    assert "self.database.record_risk_decision(risk_decision, created_at=now)" in text


def test_current_version_labels_are_not_stale():
    text = Path("app.py").read_text()
    assert "v1.8.12.11 · REALTIME STREAMER" not in text
    assert "v1.8.12.14 · REALTIME STREAMER" in text
