from __future__ import annotations

import sqlite3
import time


_RETRY_DELAYS_SECONDS = (0.10, 0.25, 0.50, 1.00, 2.00, 4.00)


def apply_v18127_database_indexes(database_cls) -> None:
    """Install Review Center indexes without making concurrent startup fragile.

    The realtime engine, remote console and Streamlit dashboard can initialize the
    same SQLite journal almost simultaneously. CREATE INDEX requires a schema
    write lock, so the reporting-only index migration must wait/retry instead of
    crashing one of those processes with ``database is locked``.

    Trading behavior is unchanged.
    """
    if getattr(database_cls, "_v18127_indexes_applied", False):
        return

    original_initialize = database_cls._initialize

    def _initialize_with_review_indexes(self) -> None:
        original_initialize(self)
        last_error: sqlite3.OperationalError | None = None
        attempts = len(_RETRY_DELAYS_SECONDS) + 1
        for attempt in range(attempts):
            try:
                with self._connect() as connection:
                    # Let SQLite wait for short-lived writers before raising BUSY.
                    connection.execute("PRAGMA busy_timeout=30000")
                    connection.executescript(
                        """
                        CREATE INDEX IF NOT EXISTS idx_strategy_signals_created_at
                            ON strategy_signals(created_at);
                        CREATE INDEX IF NOT EXISTS idx_risk_decisions_created_at
                            ON risk_decisions(created_at);
                        CREATE INDEX IF NOT EXISTS idx_agent_decisions_created_at
                            ON agent_decisions(created_at);
                        CREATE INDEX IF NOT EXISTS idx_market_snapshots_collected_at
                            ON market_snapshots(collected_at);
                        CREATE INDEX IF NOT EXISTS idx_paper_events_created_at
                            ON paper_events(created_at);
                        CREATE INDEX IF NOT EXISTS idx_shadow_events_created_at
                            ON shadow_events(created_at);
                        """
                    )
                return
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if "locked" not in message and "busy" not in message:
                    raise
                last_error = exc
                if attempt >= len(_RETRY_DELAYS_SECONDS):
                    break
                time.sleep(_RETRY_DELAYS_SECONDS[attempt])

        # Indexes only improve Review Center performance. If another process keeps
        # the schema locked through every retry, do not take the whole app down.
        # A later process/startup will retry CREATE INDEX IF NOT EXISTS safely.
        if last_error is not None:
            return

    database_cls._initialize = _initialize_with_review_indexes
    database_cls._v18127_indexes_applied = True
