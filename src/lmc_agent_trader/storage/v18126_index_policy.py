from __future__ import annotations


def apply_v18126_database_indexes(database_cls) -> None:
    """Install lightweight reporting indexes for Review Center exports.

    This hotfix is intentionally reporting-only. It does not alter trading behavior.
    """
    if getattr(database_cls, "_v18126_indexes_applied", False):
        return

    original_initialize = database_cls._initialize

    def _initialize_with_review_indexes(self) -> None:
        original_initialize(self)
        with self._connect() as connection:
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

    database_cls._initialize = _initialize_with_review_indexes
    database_cls._v18126_indexes_applied = True
