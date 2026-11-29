from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from lmc_agent_trader.storage.v18127_index_policy import apply_v18127_database_indexes


def test_review_index_policy_does_not_crash_when_schema_stays_locked(monkeypatch):
    # Keep the regression fast while still exercising every retry branch.
    monkeypatch.setattr("lmc_agent_trader.storage.v18127_index_policy._RETRY_DELAYS_SECONDS", (0.0, 0.0))

    class FakeDatabase:
        def __init__(self):
            self.initialize_calls = 0
            self.connect_calls = 0
            self._initialize()

        def _initialize(self):
            self.initialize_calls += 1

        @contextmanager
        def _connect(self):
            self.connect_calls += 1
            raise sqlite3.OperationalError("database is locked")
            yield  # pragma: no cover

    apply_v18127_database_indexes(FakeDatabase)
    database = FakeDatabase()
    assert database.initialize_calls == 1
    assert database.connect_calls == 3


def test_review_index_policy_retries_then_creates_indexes(monkeypatch):
    monkeypatch.setattr("lmc_agent_trader.storage.v18127_index_policy._RETRY_DELAYS_SECONDS", (0.0,))

    class Connection:
        def __init__(self):
            self.script = ""
            self.pragmas = []

        def execute(self, sql):
            self.pragmas.append(sql)

        def executescript(self, sql):
            self.script = sql

    class FakeDatabase:
        def __init__(self):
            self.initialize_calls = 0
            self.connect_calls = 0
            self.connection = Connection()
            self._initialize()

        def _initialize(self):
            self.initialize_calls += 1

        @contextmanager
        def _connect(self):
            self.connect_calls += 1
            if self.connect_calls == 1:
                raise sqlite3.OperationalError("database is locked")
            yield self.connection

    apply_v18127_database_indexes(FakeDatabase)
    database = FakeDatabase()
    assert database.initialize_calls == 1
    assert database.connect_calls == 2
    assert "PRAGMA busy_timeout=30000" in database.connection.pragmas
    assert "idx_risk_decisions_created_at" in database.connection.script
