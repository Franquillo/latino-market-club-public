from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from ..market_clock import as_eastern
from ..models import (
    AgentDecision,
    LiveMarketSnapshot,
    PaperPerformance,
    PaperTrade,
    ShadowTrade,
    RiskDecision,
    StrategySignal,
)


class _ClosingConnection(sqlite3.Connection):
    """SQLite connection whose context manager also closes the file handle.

    sqlite3.Connection normally commits or rolls back on ``with`` exit but
    leaves the connection open until garbage collection. The Agent Trader
    opens many short-lived connections, so relying on garbage collection can
    exhaust macOS's default file-descriptor limit during setup tests and long
    sessions.
    """

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        # A test runner or external cleanup process can remove a temporary
        # parent directory after Database construction. Re-create it on every
        # connection so SQLite never receives a path whose parent is missing.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            connection = sqlite3.connect(self.path, factory=_ClosingConnection)
        except sqlite3.OperationalError as exc:
            raise sqlite3.OperationalError(
                f"{exc} (database path: {self.path})"
            ) from exc
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS strategy_signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    reason TEXT NOT NULL,
                    context_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS risk_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    approved INTEGER NOT NULL,
                    reasons_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS market_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    collected_at TEXT NOT NULL,
                    market_session TEXT NOT NULL,
                    ready_for_analysis INTEGER NOT NULL,
                    qqq_price REAL NOT NULL,
                    qqq_vwap_1m REAL NOT NULL,
                    qqq_ema9_1m REAL NOT NULL,
                    qqq_ema20_1m REAL NOT NULL,
                    vix_price REAL,
                    option_contract_count INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    bias TEXT NOT NULL,
                    selected_contract TEXT,
                    call_alignment REAL NOT NULL,
                    put_alignment REAL NOT NULL,
                    reasons_json TEXT NOT NULL,
                    blockers_json TEXT NOT NULL,
                    call_checks_json TEXT NOT NULL DEFAULT '[]',
                    put_checks_json TEXT NOT NULL DEFAULT '[]',
                    grade TEXT NOT NULL DEFAULT 'HOLD',
                    hard_rules_passed INTEGER NOT NULL DEFAULT 0,
                    hard_failures_json TEXT NOT NULL DEFAULT '[]',
                    regime_name TEXT NOT NULL DEFAULT 'UNCLASSIFIED',
                    regime_confidence REAL NOT NULL DEFAULT 0,
                    primary_trend TEXT NOT NULL DEFAULT 'RANGE',
                    market_phase TEXT NOT NULL DEFAULT 'RANGE',
                    trend_confidence REAL NOT NULL DEFAULT 0,
                    trend_invalidation REAL,
                    brain_state_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL CHECK(status IN ('OPEN','CLOSED')),
                    side TEXT NOT NULL CHECK(side IN ('CALL','PUT')),
                    option_symbol TEXT NOT NULL,
                    option_description TEXT NOT NULL,
                    strike REAL NOT NULL,
                    expiration_date TEXT NOT NULL,
                    days_to_expiration INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT,
                    trading_date_et TEXT NOT NULL,
                    trading_week_et TEXT NOT NULL,
                    entry_underlying_price REAL NOT NULL,
                    exit_underlying_price REAL,
                    entry_option_price REAL NOT NULL,
                    exit_option_price REAL,
                    initial_stop_option_price REAL NOT NULL,
                    current_stop_option_price REAL NOT NULL,
                    target_option_price REAL NOT NULL,
                    highest_option_bid REAL NOT NULL,
                    lowest_option_bid REAL NOT NULL,
                    moved_to_breakeven INTEGER NOT NULL DEFAULT 0,
                    entry_reason TEXT NOT NULL,
                    exit_reason TEXT,
                    realized_pnl REAL,
                    max_risk_dollars REAL NOT NULL,
                    entry_fee REAL NOT NULL DEFAULT 0,
                    exit_fee REAL,
                    last_option_bid REAL,
                    last_option_ask REAL,
                    last_quote_at TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    structure_kind TEXT,
                    structure_reference_price REAL,
                    structure_exit_price REAL,
                    structure_confirmed_at TEXT,
                    setup_name TEXT NOT NULL DEFAULT 'LEGACY',
                    regime_name TEXT NOT NULL DEFAULT 'UNCLASSIFIED',
                    regime_confidence REAL NOT NULL DEFAULT 0,
                    defense_score REAL NOT NULL DEFAULT 0,
                    defense_level TEXT NOT NULL DEFAULT 'HEALTHY'
                );

                CREATE UNIQUE INDEX IF NOT EXISTS one_open_paper_trade
                ON paper_trades(status) WHERE status='OPEN';

                CREATE TABLE IF NOT EXISTS paper_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    trade_id INTEGER,
                    message TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(trade_id) REFERENCES paper_trades(id)
                );

                CREATE TABLE IF NOT EXISTS paper_trade_marks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_id INTEGER NOT NULL,
                    marked_at TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    qqq_price REAL NOT NULL,
                    option_bid REAL,
                    option_ask REAL,
                    qqq_vwap_1m REAL,
                    qqq_ema9_1m REAL,
                    qqq_ema20_1m REAL,
                    structure_reference_price REAL,
                    structure_exit_price REAL,
                    premium_stop_price REAL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(trade_id) REFERENCES paper_trades(id)
                );

                CREATE INDEX IF NOT EXISTS idx_paper_trade_marks_trade_time
                ON paper_trade_marks(trade_id, marked_at);

                CREATE TABLE IF NOT EXISTS paper_post_exit_quotes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_id INTEGER NOT NULL,
                    horizon_minutes INTEGER NOT NULL,
                    target_at TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    elapsed_seconds REAL NOT NULL,
                    qqq_price REAL NOT NULL,
                    option_bid REAL,
                    option_ask REAL,
                    quote_at TEXT,
                    FOREIGN KEY(trade_id) REFERENCES paper_trades(id),
                    UNIQUE(trade_id, horizon_minutes)
                );

                CREATE INDEX IF NOT EXISTS idx_post_exit_trade_horizon
                ON paper_post_exit_quotes(trade_id, horizon_minutes);

                CREATE TABLE IF NOT EXISTS shadow_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL CHECK(status IN ('OPEN','CLOSED')),
                    signal_key TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('CALL','PUT')),
                    setup_name TEXT NOT NULL,
                    regime_name TEXT NOT NULL DEFAULT 'UNCLASSIFIED',
                    regime_confidence REAL NOT NULL DEFAULT 0,
                    option_symbol TEXT NOT NULL,
                    option_description TEXT NOT NULL,
                    strike REAL NOT NULL,
                    expiration_date TEXT NOT NULL,
                    days_to_expiration INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT,
                    trading_date_et TEXT NOT NULL,
                    entry_underlying_price REAL NOT NULL,
                    exit_underlying_price REAL,
                    entry_option_price REAL NOT NULL,
                    exit_option_price REAL,
                    initial_stop_option_price REAL NOT NULL,
                    current_stop_option_price REAL NOT NULL,
                    highest_option_bid REAL NOT NULL,
                    lowest_option_bid REAL NOT NULL,
                    entry_fee REAL NOT NULL DEFAULT 0,
                    exit_fee REAL,
                    realized_pnl REAL,
                    entry_reason TEXT NOT NULL,
                    exit_reason TEXT,
                    last_option_bid REAL,
                    last_option_ask REAL,
                    last_quote_at TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE UNIQUE INDEX IF NOT EXISTS one_open_shadow_signal
                ON shadow_trades(signal_key) WHERE status='OPEN';

                CREATE INDEX IF NOT EXISTS idx_shadow_trade_date
                ON shadow_trades(trading_date_et, opened_at);

                CREATE TABLE IF NOT EXISTS shadow_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    shadow_trade_id INTEGER,
                    signal_key TEXT,
                    message TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(shadow_trade_id) REFERENCES shadow_trades(id)
                );

                CREATE TABLE IF NOT EXISTS opportunity_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    observed_at TEXT NOT NULL,
                    trading_date_et TEXT NOT NULL,
                    market_session TEXT NOT NULL,
                    qqq_price REAL NOT NULL,
                    decision_state TEXT NOT NULL,
                    opportunity_side TEXT NOT NULL,
                    action TEXT NOT NULL,
                    grade TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    call_alignment REAL NOT NULL,
                    put_alignment REAL NOT NULL,
                    selected_contract TEXT,
                    selected_setup TEXT,
                    best_setup TEXT,
                    best_setup_state TEXT,
                    best_setup_score REAL NOT NULL DEFAULT 0,
                    regime_name TEXT NOT NULL,
                    regime_confidence REAL NOT NULL DEFAULT 0,
                    paper_action TEXT,
                    paper_message TEXT,
                    open_trade_id INTEGER,
                    opportunity_class TEXT NOT NULL DEFAULT 'OBSERVATION',
                    shadow_action TEXT,
                    shadow_trade_ids_json TEXT NOT NULL DEFAULT '[]',
                    reentry_attempt INTEGER NOT NULL DEFAULT 0,
                    app_version TEXT NOT NULL DEFAULT '',
                    active_profile TEXT NOT NULL DEFAULT 'Custom',
                    config_hash TEXT NOT NULL DEFAULT '',
                    config_json TEXT NOT NULL DEFAULT '{}',
                    reasons_json TEXT NOT NULL DEFAULT '[]',
                    blockers_json TEXT NOT NULL DEFAULT '[]',
                    hard_failures_json TEXT NOT NULL DEFAULT '[]',
                    setup_assessments_json TEXT NOT NULL DEFAULT '[]',
                    indicators_json TEXT NOT NULL DEFAULT '{}',
                    market_json TEXT NOT NULL DEFAULT '{}',
                    gex_json TEXT NOT NULL DEFAULT '{}',
                    option_json TEXT NOT NULL DEFAULT '{}',
                    snapshot_json TEXT NOT NULL DEFAULT '{}',
                    future_return_5m REAL,
                    future_mfe_5m REAL,
                    future_mae_5m REAL,
                    future_return_10m REAL,
                    future_mfe_10m REAL,
                    future_mae_10m REAL,
                    future_return_15m REAL,
                    future_mfe_15m REAL,
                    future_mae_15m REAL,
                    future_return_30m REAL,
                    future_mfe_30m REAL,
                    future_mae_30m REAL
                );

                CREATE INDEX IF NOT EXISTS idx_opportunity_date_time
                ON opportunity_records(trading_date_et, observed_at);

                CREATE INDEX IF NOT EXISTS idx_opportunity_state
                ON opportunity_records(decision_state, trading_date_et);
                """
            )
            self._ensure_column(connection, "agent_decisions", "call_checks_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(connection, "agent_decisions", "put_checks_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(connection, "agent_decisions", "grade", "TEXT NOT NULL DEFAULT 'HOLD'")
            self._ensure_column(connection, "agent_decisions", "hard_rules_passed", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(connection, "agent_decisions", "hard_failures_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(connection, "agent_decisions", "regime_name", "TEXT NOT NULL DEFAULT 'UNCLASSIFIED'")
            self._ensure_column(connection, "agent_decisions", "regime_confidence", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(connection, "agent_decisions", "primary_trend", "TEXT NOT NULL DEFAULT 'RANGE'")
            self._ensure_column(connection, "agent_decisions", "market_phase", "TEXT NOT NULL DEFAULT 'RANGE'")
            self._ensure_column(connection, "agent_decisions", "trend_confidence", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(connection, "agent_decisions", "trend_invalidation", "REAL")
            self._ensure_column(connection, "agent_decisions", "brain_state_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(connection, "paper_trades", "structure_kind", "TEXT")
            self._ensure_column(connection, "paper_trades", "structure_reference_price", "REAL")
            self._ensure_column(connection, "paper_trades", "structure_exit_price", "REAL")
            self._ensure_column(connection, "paper_trades", "structure_confirmed_at", "TEXT")
            self._ensure_column(connection, "paper_trades", "setup_name", "TEXT NOT NULL DEFAULT 'LEGACY'")
            self._ensure_column(connection, "paper_trades", "regime_name", "TEXT NOT NULL DEFAULT 'UNCLASSIFIED'")
            self._ensure_column(connection, "paper_trades", "regime_confidence", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(connection, "paper_trades", "defense_score", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(connection, "paper_trades", "defense_level", "TEXT NOT NULL DEFAULT 'HEALTHY'")
            self._ensure_column(connection, "paper_trade_marks", "premium_stop_price", "REAL")
            self._ensure_column(connection, "opportunity_records", "app_version", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(connection, "opportunity_records", "active_profile", "TEXT NOT NULL DEFAULT 'Custom'")
            self._ensure_column(connection, "opportunity_records", "config_hash", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(connection, "opportunity_records", "config_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(connection, "opportunity_records", "opportunity_class", "TEXT NOT NULL DEFAULT 'OBSERVATION'")
            self._ensure_column(connection, "opportunity_records", "shadow_action", "TEXT")
            self._ensure_column(connection, "opportunity_records", "shadow_trade_ids_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(connection, "opportunity_records", "reentry_attempt", "INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _ensure_column(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        names = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in names:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def record_signal(self, signal: StrategySignal) -> None:
        context = asdict(signal.context)
        context["timestamp"] = signal.context.timestamp.isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO strategy_signals
                    (created_at, action, confidence, reason, context_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    signal.context.timestamp.isoformat(),
                    signal.action.value,
                    signal.confidence,
                    signal.reason,
                    json.dumps(context),
                ),
            )

    def record_risk_decision(self, decision: RiskDecision, *, created_at: datetime | None = None) -> None:
        timestamp = (created_at or datetime.now(timezone.utc)).isoformat()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO risk_decisions (created_at, approved, reasons_json) VALUES (?, ?, ?)",
                (timestamp, int(decision.approved), json.dumps(decision.reasons)),
            )

    def record_agent_signal(self, decision: AgentDecision, snapshot: LiveMarketSnapshot) -> None:
        """Journal the realtime agent decision in the legacy strategy-signal channel.

        The current realtime brain returns AgentDecision rather than StrategySignal.
        Keeping this channel populated makes Review Center exports complete without
        changing any trading decision.
        """
        context = {
            "timestamp": snapshot.collected_at.isoformat(),
            "qqq_price": snapshot.qqq_quote.price,
            "qqq_vwap_1m": snapshot.qqq_1m.vwap,
            "qqq_ema9_1m": snapshot.qqq_1m.ema9,
            "qqq_ema20_1m": snapshot.qqq_1m.ema20,
            "market_session": snapshot.market_session,
            "bias": decision.bias,
            "grade": decision.grade,
            "selected_contract": decision.selected_contract,
            "selected_setup": decision.selected_setup,
            "regime_name": decision.regime_name,
            "regime_confidence": decision.regime_confidence,
            "call_alignment": decision.call_alignment,
            "put_alignment": decision.put_alignment,
        }
        reason = " | ".join(decision.reasons[:8]) or "No decision reasons recorded"
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO strategy_signals
                    (created_at, action, confidence, reason, context_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    snapshot.collected_at.isoformat(),
                    decision.action,
                    decision.confidence,
                    reason,
                    json.dumps(_jsonable(context)),
                ),
            )

    def record_agent_decision(self, decision: AgentDecision) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_decisions (
                    created_at, action, confidence, bias, selected_contract,
                    call_alignment, put_alignment, reasons_json, blockers_json,
                    call_checks_json, put_checks_json, grade,
                    hard_rules_passed, hard_failures_json, regime_name, regime_confidence,
                    primary_trend, market_phase, trend_confidence, trend_invalidation, brain_state_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.timestamp.isoformat(),
                    decision.action,
                    decision.confidence,
                    decision.bias,
                    decision.selected_contract,
                    decision.call_alignment,
                    decision.put_alignment,
                    json.dumps(decision.reasons),
                    json.dumps(decision.blockers),
                    json.dumps(_jsonable(decision.call_checks)),
                    json.dumps(_jsonable(decision.put_checks)),
                    decision.grade,
                    int(decision.hard_rules_passed),
                    json.dumps(decision.hard_failures),
                    decision.regime_name,
                    decision.regime_confidence,
                    decision.primary_trend,
                    decision.market_phase,
                    decision.trend_confidence,
                    decision.trend_invalidation_level,
                    json.dumps(decision.market_brain_state),
                ),
            )

    def set_state(self, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO app_state (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (key, value),
            )

    def get_state(self, key: str, default: str = "") -> str:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM app_state WHERE key = ?", (key,)
            ).fetchone()
        return default if row is None else str(row[0])

    def record_market_snapshot(self, snapshot: LiveMarketSnapshot) -> None:
        payload = _jsonable(snapshot)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO market_snapshots (
                    collected_at, market_session, ready_for_analysis, qqq_price,
                    qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m, vix_price,
                    option_contract_count, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.collected_at.isoformat(),
                    snapshot.market_session,
                    int(snapshot.ready_for_analysis),
                    snapshot.qqq_quote.price,
                    snapshot.qqq_1m.vwap,
                    snapshot.qqq_1m.ema9,
                    snapshot.qqq_1m.ema20,
                    None if snapshot.vix_quote is None else snapshot.vix_quote.price,
                    snapshot.option_contract_count,
                    json.dumps(payload),
                ),
            )

    def recent_signals(self, limit: int = 25) -> list[dict[str, object]]:
        return self._rows(
            "SELECT created_at, action, confidence, reason FROM strategy_signals ORDER BY id DESC LIMIT ?",
            (limit,),
        )

    def recent_agent_decisions(self, limit: int = 25) -> list[dict[str, object]]:
        return self._rows(
            """
            SELECT created_at, action, confidence, bias, grade,
                   hard_rules_passed, selected_contract,
                   call_alignment, put_alignment, regime_name, regime_confidence,
                   primary_trend, market_phase, trend_confidence, trend_invalidation
            FROM agent_decisions ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )

    def recent_market_snapshots(self, limit: int = 25) -> list[dict[str, object]]:
        return self._rows(
            """
            SELECT collected_at, market_session, ready_for_analysis,
                   qqq_price, qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m,
                   vix_price, option_contract_count
            FROM market_snapshots ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )

    def recent_market_snapshot_payloads(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT snapshot_json FROM market_snapshots ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        output: list[dict[str, Any]] = []
        for row in rows:
            try:
                value = json.loads(str(row[0]))
                if isinstance(value, dict):
                    output.append(value)
            except Exception:
                continue
        return output

    def open_paper_trade(
        self,
        *,
        side: str,
        option_symbol: str,
        option_description: str,
        strike: float,
        expiration_date: str,
        days_to_expiration: int,
        quantity: int,
        opened_at: datetime,
        trading_date_et: str,
        trading_week_et: str,
        entry_underlying_price: float,
        entry_option_price: float,
        initial_stop_option_price: float,
        target_option_price: float,
        entry_reason: str,
        max_risk_dollars: float,
        entry_fee: float,
        option_bid: float | None,
        option_ask: float | None,
        quote_at: datetime | None,
        structure_kind: str | None = None,
        structure_reference_price: float | None = None,
        structure_exit_price: float | None = None,
        structure_confirmed_at: datetime | None = None,
        setup_name: str = "LEGACY",
        regime_name: str = "UNCLASSIFIED",
        regime_confidence: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> PaperTrade:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO paper_trades (
                    status, side, option_symbol, option_description, strike,
                    expiration_date, days_to_expiration, quantity, opened_at,
                    trading_date_et, trading_week_et, entry_underlying_price,
                    entry_option_price, initial_stop_option_price,
                    current_stop_option_price, target_option_price,
                    highest_option_bid, lowest_option_bid, moved_to_breakeven,
                    entry_reason, max_risk_dollars, entry_fee, last_option_bid,
                    last_option_ask, last_quote_at, metadata_json,
                    structure_kind, structure_reference_price,
                    structure_exit_price, structure_confirmed_at,
                    setup_name, regime_name, regime_confidence
                ) VALUES ('OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    side,
                    option_symbol,
                    option_description,
                    strike,
                    expiration_date,
                    days_to_expiration,
                    quantity,
                    opened_at.isoformat(),
                    trading_date_et,
                    trading_week_et,
                    entry_underlying_price,
                    entry_option_price,
                    initial_stop_option_price,
                    initial_stop_option_price,
                    target_option_price,
                    option_bid if option_bid is not None else entry_option_price,
                    option_bid if option_bid is not None else entry_option_price,
                    entry_reason,
                    max_risk_dollars,
                    entry_fee,
                    option_bid,
                    option_ask,
                    None if quote_at is None else quote_at.isoformat(),
                    json.dumps(metadata or {}),
                    structure_kind,
                    structure_reference_price,
                    structure_exit_price,
                    None if structure_confirmed_at is None else structure_confirmed_at.isoformat(),
                    setup_name,
                    regime_name,
                    float(regime_confidence),
                ),
            )
            trade_id = int(cursor.lastrowid)
        trade = self.get_paper_trade(trade_id)
        assert trade is not None
        self.record_paper_event(opened_at, "ENTRY", trade.id, f"Opened {side} {option_symbol} at ${entry_option_price:.2f}")
        return trade

    def get_paper_trade(self, trade_id: int) -> PaperTrade | None:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT * FROM paper_trades WHERE id=?", (trade_id,)).fetchone()
        return None if row is None else _row_to_paper_trade(row)

    def get_open_paper_trade(self) -> PaperTrade | None:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM paper_trades WHERE status='OPEN' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return None if row is None else _row_to_paper_trade(row)

    def update_open_paper_trade(
        self,
        trade_id: int,
        *,
        option_bid: float,
        option_ask: float | None,
        quote_at: datetime | None,
        current_stop: float | None = None,
        moved_to_breakeven: bool | None = None,
        structure_kind: str | None = None,
        structure_reference_price: float | None = None,
        structure_exit_price: float | None = None,
        structure_confirmed_at: datetime | None = None,
        defense_score: float | None = None,
        defense_level: str | None = None,
    ) -> PaperTrade:
        trade = self.get_paper_trade(trade_id)
        if trade is None or trade.status != "OPEN":
            raise ValueError("Paper trade is not open")
        high = max(trade.highest_option_bid, option_bid)
        low = min(trade.lowest_option_bid, option_bid)
        stop = trade.current_stop_option_price if current_stop is None else current_stop
        moved = trade.moved_to_breakeven if moved_to_breakeven is None else moved_to_breakeven
        structure_kind_value = trade.structure_kind if structure_kind is None else structure_kind
        structure_reference_value = trade.structure_reference_price if structure_reference_price is None else structure_reference_price
        structure_exit_value = trade.structure_exit_price if structure_exit_price is None else structure_exit_price
        structure_confirmed_value = trade.structure_confirmed_at if structure_confirmed_at is None else structure_confirmed_at
        defense_score_value = trade.defense_score if defense_score is None else float(defense_score)
        defense_level_value = trade.defense_level if defense_level is None else str(defense_level)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE paper_trades SET
                    highest_option_bid=?, lowest_option_bid=?,
                    current_stop_option_price=?, moved_to_breakeven=?,
                    last_option_bid=?, last_option_ask=?, last_quote_at=?,
                    structure_kind=?, structure_reference_price=?,
                    structure_exit_price=?, structure_confirmed_at=?,
                    defense_score=?, defense_level=?
                WHERE id=? AND status='OPEN'
                """,
                (
                    high,
                    low,
                    stop,
                    int(moved),
                    option_bid,
                    option_ask,
                    None if quote_at is None else quote_at.isoformat(),
                    structure_kind_value,
                    structure_reference_value,
                    structure_exit_value,
                    None if structure_confirmed_value is None else structure_confirmed_value.isoformat(),
                    defense_score_value,
                    defense_level_value,
                    trade_id,
                ),
            )
        updated = self.get_paper_trade(trade_id)
        assert updated is not None
        return updated

    def close_paper_trade(
        self,
        trade_id: int,
        *,
        closed_at: datetime,
        exit_underlying_price: float,
        exit_option_price: float,
        exit_reason: str,
        exit_fee: float = 0.0,
    ) -> PaperTrade:
        trade = self.get_paper_trade(trade_id)
        if trade is None or trade.status != "OPEN":
            raise ValueError("Paper trade is not open")
        pnl = round((exit_option_price - trade.entry_option_price) * 100.0 * trade.quantity - trade.entry_fee - exit_fee, 2)
        high = max(trade.highest_option_bid, exit_option_price)
        low = min(trade.lowest_option_bid, exit_option_price)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE paper_trades SET
                    status='CLOSED', closed_at=?, exit_underlying_price=?,
                    exit_option_price=?, exit_reason=?, realized_pnl=?, exit_fee=?,
                    highest_option_bid=?, lowest_option_bid=?,
                    last_option_bid=?, last_quote_at=?
                WHERE id=? AND status='OPEN'
                """,
                (
                    closed_at.isoformat(),
                    exit_underlying_price,
                    exit_option_price,
                    exit_reason,
                    pnl,
                    exit_fee,
                    high,
                    low,
                    exit_option_price,
                    closed_at.isoformat(),
                    trade_id,
                ),
            )
        closed = self.get_paper_trade(trade_id)
        assert closed is not None
        self.record_paper_event(closed_at, "EXIT", closed.id, f"Closed at ${exit_option_price:.2f}: {exit_reason}; P&L ${pnl:.2f}")
        return closed

    def recent_closed_paper_trades_since(self, closed_after: datetime) -> list[PaperTrade]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """SELECT * FROM paper_trades
                WHERE status='CLOSED' AND closed_at>=? ORDER BY closed_at, id""",
                (closed_after.isoformat(),),
            ).fetchall()
        return [_row_to_paper_trade(row) for row in rows]

    def recorded_post_exit_horizons(self, trade_id: int) -> set[int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT horizon_minutes FROM paper_post_exit_quotes WHERE trade_id=?",
                (trade_id,),
            ).fetchall()
        return {int(row[0]) for row in rows}

    def record_post_exit_quote(
        self,
        trade_id: int,
        *,
        horizon_minutes: int,
        target_at: datetime,
        captured_at: datetime,
        qqq_price: float,
        option_bid: float | None,
        option_ask: float | None,
        quote_at: datetime | None,
    ) -> bool:
        elapsed = (captured_at - target_at).total_seconds()
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO paper_post_exit_quotes (
                    trade_id, horizon_minutes, target_at, captured_at, elapsed_seconds,
                    qqq_price, option_bid, option_ask, quote_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    trade_id, int(horizon_minutes), target_at.isoformat(),
                    captured_at.isoformat(), float(elapsed), float(qqq_price),
                    option_bid, option_ask, None if quote_at is None else quote_at.isoformat(),
                ),
            )
            return cursor.rowcount > 0

    def post_exit_quotes_for_trade_ids(self, trade_ids: list[int]) -> list[dict[str, object]]:
        if not trade_ids:
            return []
        placeholders = ",".join("?" for _ in trade_ids)
        return self._rows(
            f"""SELECT * FROM paper_post_exit_quotes
            WHERE trade_id IN ({placeholders}) ORDER BY trade_id, horizon_minutes""",
            tuple(trade_ids),
        )

    def post_exit_option_symbols_to_monitor(
        self,
        *,
        now: datetime,
        horizons_minutes: list[int] | tuple[int, ...],
        tolerance_seconds: float = 90.0,
    ) -> set[str]:
        """Return recently closed option symbols still needed for follow-through quotes.

        The real-time Streamer normally follows only the current call/put
        candidates and open positions. Closed contracts must remain subscribed
        until every configured post-exit horizon has been captured; otherwise the
        5/10/15-minute evidence can silently disappear after the next context
        refresh.
        """
        horizons = sorted({int(value) for value in horizons_minutes if int(value) > 0})
        if not horizons:
            return set()
        current = _as_utc_datetime(now)
        tolerance = max(0.0, float(tolerance_seconds))
        cutoff = current - timedelta(minutes=max(horizons), seconds=tolerance + 5.0)
        trades = self.recent_closed_paper_trades_since(cutoff)
        if not trades:
            return set()
        captured_rows = self.post_exit_quotes_for_trade_ids([trade.id for trade in trades])
        captured: dict[int, set[int]] = {}
        for row in captured_rows:
            captured.setdefault(int(row["trade_id"]), set()).add(int(row["horizon_minutes"]))

        desired: set[str] = set()
        latest_horizon = max(horizons)
        for trade in trades:
            if trade.closed_at is None:
                continue
            closed_at = _as_utc_datetime(trade.closed_at)
            monitoring_ends = closed_at + timedelta(minutes=latest_horizon, seconds=tolerance)
            if current > monitoring_ends:
                continue
            missing = set(horizons) - captured.get(trade.id, set())
            if missing:
                desired.add(trade.option_symbol)
        return desired

    def record_paper_event(
        self,
        created_at: datetime,
        event_type: str,
        trade_id: int | None,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO paper_events (created_at, event_type, trade_id, message, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (created_at.isoformat(), event_type, trade_id, message, json.dumps(payload or {})),
            )

    def recent_paper_events(self, limit: int = 100) -> list[dict[str, object]]:
        return self._rows(
            "SELECT created_at, event_type, trade_id, message FROM paper_events ORDER BY id DESC LIMIT ?",
            (limit,),
        )

    def paper_events_for_trade(self, trade_id: int, limit: int = 200) -> list[dict[str, object]]:
        return self._rows(
            "SELECT created_at, event_type, trade_id, message FROM paper_events WHERE trade_id=? ORDER BY id ASC LIMIT ?",
            (trade_id, limit),
        )

    def record_trade_mark(
        self,
        trade_id: int,
        *,
        marked_at: datetime,
        phase: str,
        qqq_price: float,
        option_bid: float | None,
        option_ask: float | None,
        qqq_vwap_1m: float | None = None,
        qqq_ema9_1m: float | None = None,
        qqq_ema20_1m: float | None = None,
        structure_reference_price: float | None = None,
        structure_exit_price: float | None = None,
        premium_stop_price: float | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO paper_trade_marks (
                    trade_id, marked_at, phase, qqq_price, option_bid, option_ask,
                    qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m,
                    structure_reference_price, structure_exit_price, premium_stop_price, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_id,
                    marked_at.isoformat(),
                    phase,
                    qqq_price,
                    option_bid,
                    option_ask,
                    qqq_vwap_1m,
                    qqq_ema9_1m,
                    qqq_ema20_1m,
                    structure_reference_price,
                    structure_exit_price,
                    premium_stop_price,
                    json.dumps(payload or {}),
                ),
            )

    def paper_trade_marks(self, trade_id: int) -> list[dict[str, object]]:
        return self._rows(
            """
            SELECT marked_at, phase, qqq_price, option_bid, option_ask,
                   qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m,
                   structure_reference_price, structure_exit_price, premium_stop_price
            FROM paper_trade_marks
            WHERE trade_id=?
            ORDER BY marked_at ASC, id ASC
            """,
            (trade_id,),
        )

    def recent_paper_trades(self, limit: int = 100) -> list[dict[str, object]]:
        return self._rows(
            """
            SELECT id, status, side, option_symbol, strike, expiration_date,
                   quantity, opened_at, closed_at, entry_underlying_price,
                   exit_underlying_price, entry_option_price, exit_option_price,
                   initial_stop_option_price, current_stop_option_price,
                   target_option_price, moved_to_breakeven, exit_reason,
                   realized_pnl, max_risk_dollars, entry_fee, exit_fee,
                   structure_kind, structure_reference_price,
                   structure_exit_price, structure_confirmed_at,
                   setup_name, regime_name, regime_confidence, defense_score, defense_level
            FROM paper_trades ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )

    def paper_trades_today(self, trading_date_et: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM paper_trades WHERE trading_date_et=?",
                (trading_date_et,),
            ).fetchone()
        return int(row[0] if row else 0)

    def paper_pnl_for_date(self, trading_date_et: str) -> float:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(realized_pnl),0) FROM paper_trades WHERE status='CLOSED' AND trading_date_et=?",
                (trading_date_et,),
            ).fetchone()
        return float(row[0] if row else 0.0)

    def paper_pnl_for_week(self, trading_week_et: str) -> float:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(realized_pnl),0) FROM paper_trades WHERE status='CLOSED' AND trading_week_et=?",
                (trading_week_et,),
            ).fetchone()
        return float(row[0] if row else 0.0)

    def paper_green_day_state_for_date(self, trading_date_et: str) -> dict[str, float | int]:
        """Return realized high-water statistics used by Green Day Protection.

        Losses since peak are intentionally non-consecutive: a small winner does not
        erase prior failed attempts unless cumulative realized P&L makes a new daily
        high-water mark. This prevents an excellent day from being slowly churned away.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT realized_pnl, max_risk_dollars
                FROM paper_trades
                WHERE status='CLOSED' AND trading_date_et=?
                ORDER BY closed_at ASC, id ASC""",
                (trading_date_et,),
            ).fetchall()
        cumulative = 0.0
        peak = 0.0
        losses_since_peak = 0
        best_trade_r = 0.0
        for pnl_raw, risk_raw in rows:
            pnl = float(pnl_raw or 0.0)
            risk = float(risk_raw or 0.0)
            cumulative += pnl
            if risk > 0:
                best_trade_r = max(best_trade_r, pnl / risk)
            if cumulative > peak + 1e-9:
                peak = cumulative
                losses_since_peak = 0
            elif peak > 0 and pnl < 0:
                losses_since_peak += 1
        return {
            "daily_pnl": round(cumulative, 2),
            "daily_peak_pnl": round(peak, 2),
            "losses_since_daily_peak": int(losses_since_peak),
            "best_trade_r_today": round(best_trade_r, 4),
        }

    def consecutive_paper_losses(self) -> int:
        """Legacy all-history streak. Prefer the daily-scoped method for risk controls.

        A trade that reached fee-adjusted breakeven protection and only finishes
        slightly negative inside its round-trip fee envelope is neutral, not a
        failed attempt. That neutral trade breaks the consecutive-loss streak.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT realized_pnl, moved_to_breakeven, entry_fee, exit_fee
                FROM paper_trades WHERE status='CLOSED' ORDER BY id DESC"""
            ).fetchall()
        return _count_trailing_losses(rows)

    def consecutive_paper_losses_for_date(self, trading_date_et: str) -> int:
        """Count the trailing *real-loss* streak inside one Eastern trading date.

        Protected breakevens that end slightly red only because of commissions
        are classified as neutral for this circuit breaker.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT realized_pnl, moved_to_breakeven, entry_fee, exit_fee
                FROM paper_trades
                WHERE status='CLOSED' AND trading_date_et=? ORDER BY id DESC""",
                (trading_date_et,),
            ).fetchall()
        return _count_trailing_losses(rows)

    def last_paper_exit_at(self) -> datetime | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT closed_at FROM paper_trades WHERE status='CLOSED' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return None if row is None or row[0] is None else datetime.fromisoformat(str(row[0]))

    def paper_performance(self) -> PaperPerformance:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT side, realized_pnl FROM paper_trades WHERE status='CLOSED' ORDER BY id ASC"
            ).fetchall()
        if not rows:
            return PaperPerformance()
        pnls = [float(row[1] or 0.0) for row in rows]
        wins = [pnl for pnl in pnls if pnl > 0]
        losses = [pnl for pnl in pnls if pnl < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        cumulative = 0.0
        peak = 0.0
        max_drawdown = 0.0
        for pnl in pnls:
            cumulative += pnl
            peak = max(peak, cumulative)
            max_drawdown = max(max_drawdown, peak - cumulative)
        calls_pnl = sum(float(row[1] or 0.0) for row in rows if row[0] == "CALL")
        puts_pnl = sum(float(row[1] or 0.0) for row in rows if row[0] == "PUT")
        count = len(pnls)
        return PaperPerformance(
            closed_trades=count,
            wins=len(wins),
            losses=len(losses),
            win_rate=round(100.0 * len(wins) / count, 1),
            total_pnl=round(sum(pnls), 2),
            average_winner=round(gross_win / len(wins), 2) if wins else 0.0,
            average_loser=round(sum(losses) / len(losses), 2) if losses else 0.0,
            profit_factor=None if gross_loss == 0 else round(gross_win / gross_loss, 2),
            expectancy=round(sum(pnls) / count, 2),
            max_drawdown=round(max_drawdown, 2),
            calls_pnl=round(calls_pnl, 2),
            puts_pnl=round(puts_pnl, 2),
        )


    def paper_performance_for_date(self, trading_date_et: str) -> dict[str, object]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT realized_pnl FROM paper_trades WHERE status='CLOSED' AND trading_date_et=? ORDER BY id ASC",
                (trading_date_et,),
            ).fetchall()
        pnls = [float(row[0] or 0.0) for row in rows]
        wins = [value for value in pnls if value > 0]
        losses = [value for value in pnls if value < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        return {
            "closed_trades": len(pnls),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
            "total_pnl": round(sum(pnls), 2),
            "expectancy": round(sum(pnls) / len(pnls), 2) if pnls else 0.0,
            "profit_factor": None if gross_loss == 0 else round(gross_win / gross_loss, 2),
        }

    def paper_session_count(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(DISTINCT trading_date_et) FROM paper_trades"
            ).fetchone()
        return int(row[0] if row else 0)

    def paper_breakdown(self) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT side, opened_at, realized_pnl FROM paper_trades WHERE status='CLOSED' ORDER BY id ASC"
            ).fetchall()
        side_groups: dict[str, list[float]] = {"CALL": [], "PUT": []}
        time_groups: dict[str, list[float]] = {
            "Opening 9:45–10:30": [],
            "Morning 10:30–12:00": [],
            "Midday 12:00–2:00": [],
            "Afternoon 2:00–3:15": [],
        }
        from ..market_clock import as_eastern
        for side, opened_at, pnl_raw in rows:
            pnl = float(pnl_raw or 0.0)
            side_groups.setdefault(str(side), []).append(pnl)
            clock = as_eastern(datetime.fromisoformat(str(opened_at))).time()
            if clock < datetime.strptime("10:30", "%H:%M").time():
                bucket = "Opening 9:45–10:30"
            elif clock < datetime.strptime("12:00", "%H:%M").time():
                bucket = "Morning 10:30–12:00"
            elif clock < datetime.strptime("14:00", "%H:%M").time():
                bucket = "Midday 12:00–2:00"
            else:
                bucket = "Afternoon 2:00–3:15"
            time_groups[bucket].append(pnl)

        def summarize(groups: dict[str, list[float]], label: str) -> list[dict[str, object]]:
            output: list[dict[str, object]] = []
            for name, values in groups.items():
                wins = sum(value > 0 for value in values)
                output.append({
                    label: name,
                    "Trades": len(values),
                    "Win rate %": round(100.0 * wins / len(values), 1) if values else 0.0,
                    "P&L": round(sum(values), 2),
                    "Expectancy": round(sum(values) / len(values), 2) if values else 0.0,
                })
            return output
        return summarize(side_groups, "Side"), summarize(time_groups, "Entry window")

    def paper_setup_breakdown(self) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT setup_name, side, realized_pnl FROM paper_trades WHERE status='CLOSED' ORDER BY id ASC"
            ).fetchall()
        groups: dict[tuple[str, str], list[float]] = {}
        for setup_name, side, pnl in rows:
            groups.setdefault((str(setup_name or "LEGACY"), str(side)), []).append(float(pnl or 0.0))
        output: list[dict[str, object]] = []
        for (setup_name, side), values in sorted(groups.items()):
            wins = sum(value > 0 for value in values)
            losses = [value for value in values if value < 0]
            winners = [value for value in values if value > 0]
            output.append({
                "Setup": setup_name,
                "Side": side,
                "Trades": len(values),
                "Win rate %": round(100.0 * wins / len(values), 1) if values else 0.0,
                "Average winner": round(sum(winners) / len(winners), 2) if winners else 0.0,
                "Average loser": round(sum(losses) / len(losses), 2) if losses else 0.0,
                "P&L": round(sum(values), 2),
                "Expectancy": round(sum(values) / len(values), 2) if values else 0.0,
            })
        return output

    def open_shadow_trade(
        self,
        *,
        signal_key: str,
        side: str,
        setup_name: str,
        regime_name: str,
        regime_confidence: float,
        option_symbol: str,
        option_description: str,
        strike: float,
        expiration_date: str,
        days_to_expiration: int,
        quantity: int,
        opened_at: datetime,
        trading_date_et: str,
        entry_underlying_price: float,
        entry_option_price: float,
        initial_stop_option_price: float,
        entry_fee: float,
        entry_reason: str,
        option_bid: float | None,
        option_ask: float | None,
        quote_at: datetime | None,
        metadata: Any,
    ) -> ShadowTrade:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            cursor = connection.execute(
                """
                INSERT INTO shadow_trades (
                    status, signal_key, side, setup_name, regime_name, regime_confidence,
                    option_symbol, option_description, strike, expiration_date,
                    days_to_expiration, quantity, opened_at, trading_date_et,
                    entry_underlying_price, entry_option_price,
                    initial_stop_option_price, current_stop_option_price,
                    highest_option_bid, lowest_option_bid, entry_fee,
                    entry_reason, last_option_bid, last_option_ask, last_quote_at,
                    metadata_json
                ) VALUES ('OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal_key, side, setup_name, regime_name, regime_confidence,
                    option_symbol, option_description, strike, expiration_date,
                    days_to_expiration, quantity, opened_at.isoformat(), trading_date_et,
                    entry_underlying_price, entry_option_price,
                    initial_stop_option_price, initial_stop_option_price,
                    float(option_bid if option_bid is not None else entry_option_price),
                    float(option_bid if option_bid is not None else entry_option_price),
                    entry_fee, entry_reason, option_bid, option_ask,
                    None if quote_at is None else quote_at.isoformat(),
                    json.dumps(_jsonable(metadata)),
                ),
            )
            row = connection.execute("SELECT * FROM shadow_trades WHERE id=?", (int(cursor.lastrowid),)).fetchone()
        assert row is not None
        return _row_to_shadow_trade(row)

    def open_shadow_trades(self) -> list[ShadowTrade]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute("SELECT * FROM shadow_trades WHERE status='OPEN' ORDER BY id ASC").fetchall()
        return [_row_to_shadow_trade(row) for row in rows]

    def open_shadow_signal_keys(self) -> set[str]:
        with self._connect() as connection:
            rows = connection.execute("SELECT signal_key FROM shadow_trades WHERE status='OPEN'").fetchall()
        return {str(row[0]) for row in rows}

    def open_shadow_symbols(self) -> set[str]:
        with self._connect() as connection:
            rows = connection.execute("SELECT DISTINCT option_symbol FROM shadow_trades WHERE status='OPEN'").fetchall()
        return {str(row[0]) for row in rows}

    def update_shadow_trade(
        self,
        trade_id: int,
        *,
        option_bid: float,
        option_ask: float | None,
        quote_at: datetime | None,
        current_stop: float,
    ) -> ShadowTrade:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT * FROM shadow_trades WHERE id=? AND status='OPEN'", (trade_id,)).fetchone()
            if row is None:
                raise ValueError(f"Open shadow trade {trade_id} was not found")
            high = max(float(row["highest_option_bid"]), option_bid)
            low = min(float(row["lowest_option_bid"]), option_bid)
            connection.execute(
                """
                UPDATE shadow_trades SET current_stop_option_price=?, highest_option_bid=?,
                    lowest_option_bid=?, last_option_bid=?, last_option_ask=?, last_quote_at=?
                WHERE id=? AND status='OPEN'
                """,
                (
                    current_stop, high, low, option_bid, option_ask,
                    None if quote_at is None else quote_at.isoformat(), trade_id,
                ),
            )
            updated = connection.execute("SELECT * FROM shadow_trades WHERE id=?", (trade_id,)).fetchone()
        assert updated is not None
        return _row_to_shadow_trade(updated)

    def close_shadow_trade(
        self,
        trade_id: int,
        *,
        closed_at: datetime,
        exit_underlying_price: float,
        exit_option_price: float,
        exit_reason: str,
        exit_fee: float,
    ) -> ShadowTrade:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT * FROM shadow_trades WHERE id=? AND status='OPEN'", (trade_id,)).fetchone()
            if row is None:
                raise ValueError(f"Open shadow trade {trade_id} was not found")
            realized = round(
                (exit_option_price - float(row["entry_option_price"])) * 100.0 * int(row["quantity"])
                - float(row["entry_fee"] or 0.0) - exit_fee,
                2,
            )
            high = max(float(row["highest_option_bid"]), exit_option_price)
            low = min(float(row["lowest_option_bid"]), exit_option_price)
            connection.execute(
                """
                UPDATE shadow_trades SET status='CLOSED', closed_at=?, exit_underlying_price=?,
                    exit_option_price=?, exit_reason=?, exit_fee=?, realized_pnl=?,
                    highest_option_bid=?, lowest_option_bid=?, last_option_bid=?
                WHERE id=? AND status='OPEN'
                """,
                (
                    closed_at.isoformat(), exit_underlying_price, exit_option_price,
                    exit_reason, exit_fee, realized, high, low, exit_option_price, trade_id,
                ),
            )
            updated = connection.execute("SELECT * FROM shadow_trades WHERE id=?", (trade_id,)).fetchone()
        assert updated is not None
        return _row_to_shadow_trade(updated)

    def record_shadow_event(
        self,
        created_at: datetime,
        event_type: str,
        shadow_trade_id: int | None,
        signal_key: str | None,
        message: str,
        payload: Any = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO shadow_events (created_at, event_type, shadow_trade_id, signal_key, message, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (created_at.isoformat(), event_type, shadow_trade_id, signal_key, message, json.dumps(_jsonable(payload or {}))),
            )

    def shadow_trades_for_date(self, trading_date_et: str) -> list[dict[str, object]]:
        return self._rows(
            "SELECT * FROM shadow_trades WHERE trading_date_et=? ORDER BY opened_at ASC, id ASC",
            (trading_date_et,),
        )

    def recent_shadow_trades(self, limit: int = 100) -> list[dict[str, object]]:
        return self._rows("SELECT * FROM shadow_trades ORDER BY id DESC LIMIT ?", (limit,))

    def shadow_trades_today(self, trading_date_et: str) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) FROM shadow_trades WHERE trading_date_et=?", (trading_date_et,)).fetchone()
        return int(row[0] if row else 0)

    def shadow_performance(self, trading_date_et: str | None = None) -> dict[str, object]:
        sql = "SELECT setup_name, regime_name, side, realized_pnl FROM shadow_trades WHERE status='CLOSED'"
        params: tuple[Any, ...] = ()
        if trading_date_et is not None:
            sql += " AND trading_date_et=?"
            params = (trading_date_et,)
        sql += " ORDER BY id ASC"
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        pnls = [float(row[3] or 0.0) for row in rows]
        wins = [value for value in pnls if value > 0]
        losses = [value for value in pnls if value < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        return {
            "closed_trades": len(pnls),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
            "total_pnl": round(sum(pnls), 2),
            "expectancy": round(sum(pnls) / len(pnls), 2) if pnls else 0.0,
            "profit_factor": None if gross_loss == 0 else round(gross_win / gross_loss, 2),
        }

    def shadow_breakdown(self, trading_date_et: str | None = None) -> list[dict[str, object]]:
        sql = "SELECT setup_name, regime_name, side, realized_pnl FROM shadow_trades WHERE status='CLOSED'"
        params: tuple[Any, ...] = ()
        if trading_date_et is not None:
            sql += " AND trading_date_et=?"
            params = (trading_date_et,)
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        groups: dict[tuple[str, str, str], list[float]] = {}
        for setup_name, regime_name, side, pnl in rows:
            groups.setdefault((str(setup_name), str(regime_name), str(side)), []).append(float(pnl or 0.0))
        output: list[dict[str, object]] = []
        for (setup_name, regime_name, side), values in sorted(groups.items()):
            wins = sum(value > 0 for value in values)
            output.append({
                "Setup": setup_name,
                "Regime": regime_name,
                "Side": side,
                "Trades": len(values),
                "Win rate %": round(100.0 * wins / len(values), 1) if values else 0.0,
                "P&L": round(sum(values), 2),
                "Expectancy": round(sum(values) / len(values), 2) if values else 0.0,
            })
        return output

    def record_opportunity(
        self,
        *,
        observed_at: datetime,
        trading_date_et: str,
        market_session: str,
        qqq_price: float,
        decision_state: str,
        opportunity_side: str,
        action: str,
        grade: str,
        confidence: float,
        call_alignment: float,
        put_alignment: float,
        selected_contract: str | None,
        selected_setup: str | None,
        best_setup: str | None,
        best_setup_state: str | None,
        best_setup_score: float,
        regime_name: str,
        regime_confidence: float,
        paper_action: str | None,
        paper_message: str | None,
        open_trade_id: int | None,
        opportunity_class: str = "OBSERVATION",
        shadow_action: str | None = None,
        shadow_trade_ids: Any = (),
        reentry_attempt: bool = False,
        app_version: str = "",
        active_profile: str,
        config_hash: str,
        config: Any,
        reasons: Any,
        blockers: Any,
        hard_failures: Any,
        setup_assessments: Any,
        indicators: Any,
        market: Any,
        gex: Any,
        option: Any,
        snapshot: Any,
    ) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO opportunity_records (
                    observed_at, trading_date_et, market_session, qqq_price,
                    decision_state, opportunity_side, action, grade, confidence,
                    call_alignment, put_alignment, selected_contract, selected_setup,
                    best_setup, best_setup_state, best_setup_score, regime_name,
                    regime_confidence, paper_action, paper_message, open_trade_id,
                    opportunity_class, shadow_action, shadow_trade_ids_json, reentry_attempt,
                    app_version, active_profile, config_hash, config_json,
                    reasons_json, blockers_json, hard_failures_json,
                    setup_assessments_json, indicators_json, market_json, gex_json,
                    option_json, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    observed_at.isoformat(), trading_date_et, market_session, qqq_price,
                    decision_state, opportunity_side, action, grade, confidence,
                    call_alignment, put_alignment, selected_contract, selected_setup,
                    best_setup, best_setup_state, best_setup_score, regime_name,
                    regime_confidence, paper_action, paper_message, open_trade_id,
                    opportunity_class, shadow_action, json.dumps(_jsonable(shadow_trade_ids)), int(reentry_attempt),
                    app_version, active_profile, config_hash, json.dumps(_jsonable(config)),
                    json.dumps(_jsonable(reasons)), json.dumps(_jsonable(blockers)),
                    json.dumps(_jsonable(hard_failures)), json.dumps(_jsonable(setup_assessments)),
                    json.dumps(_jsonable(indicators)), json.dumps(_jsonable(market)),
                    json.dumps(_jsonable(gex)), json.dumps(_jsonable(option)),
                    json.dumps(_jsonable(snapshot)),
                ),
            )
            return int(cursor.lastrowid)

    def update_opportunity_outcomes(self, now: datetime, horizons: tuple[int, ...] = (5, 10, 15, 30)) -> int:
        """Label prior observations using only prices recorded after each decision."""
        if now.tzinfo is None:
            now = now.replace(tzinfo=datetime.now().astimezone().tzinfo)
        trading_date_et = as_eastern(now).date().isoformat()
        updates = 0
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            for horizon in horizons:
                return_col = f"future_return_{horizon}m"
                mfe_col = f"future_mfe_{horizon}m"
                mae_col = f"future_mae_{horizon}m"
                rows = connection.execute(
                    f"SELECT id, observed_at, trading_date_et, qqq_price, opportunity_side FROM opportunity_records WHERE {return_col} IS NULL AND trading_date_et=? ORDER BY id ASC LIMIT 1500",
                    (trading_date_et,),
                ).fetchall()
                for row in rows:
                    start = datetime.fromisoformat(str(row["observed_at"]))
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=now.tzinfo)
                    target = start + timedelta(minutes=horizon)
                    if now < target:
                        continue
                    prices = connection.execute(
                        """
                        SELECT observed_at, qqq_price FROM opportunity_records
                        WHERE trading_date_et=? AND observed_at>? AND observed_at<=?
                        ORDER BY observed_at ASC
                        """,
                        (str(row["trading_date_et"]), start.isoformat(), target.isoformat()),
                    ).fetchall()
                    if not prices:
                        continue
                    start_price = float(row["qqq_price"])
                    values = [float(item["qqq_price"]) for item in prices]
                    endpoint = values[-1]
                    side = str(row["opportunity_side"])
                    direction = -1.0 if side == "PUT" else 1.0
                    future_return = direction * 100.0 * (endpoint / start_price - 1.0)
                    directional_moves = [direction * 100.0 * (value / start_price - 1.0) for value in values]
                    mfe = max(0.0, max(directional_moves))
                    mae = min(0.0, min(directional_moves))
                    connection.execute(
                        f"UPDATE opportunity_records SET {return_col}=?, {mfe_col}=?, {mae_col}=? WHERE id=?",
                        (round(future_return, 4), round(mfe, 4), round(mae, 4), int(row["id"])),
                    )
                    updates += 1
        return updates

    def opportunity_dates(self, limit: int = 60) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT trading_date_et FROM opportunity_records GROUP BY trading_date_et ORDER BY trading_date_et DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def opportunities_for_date(self, trading_date_et: str) -> list[dict[str, object]]:
        return self._rows(
            """
            SELECT id, observed_at, qqq_price, decision_state, opportunity_side,
                   action, grade, confidence, call_alignment, put_alignment,
                   selected_contract, selected_setup, best_setup, best_setup_state,
                   best_setup_score, regime_name, regime_confidence, paper_action,
                   paper_message, open_trade_id, opportunity_class, shadow_action,
                   shadow_trade_ids_json, reentry_attempt, app_version, active_profile, config_hash,
                   future_return_5m, future_mfe_5m, future_mae_5m,
                   future_return_10m, future_mfe_10m, future_mae_10m,
                   future_return_15m, future_mfe_15m, future_mae_15m,
                   future_return_30m, future_mfe_30m, future_mae_30m
            FROM opportunity_records
            WHERE trading_date_et=? ORDER BY observed_at ASC, id ASC
            """,
            (trading_date_et,),
        )

    def opportunity_detail(self, opportunity_id: int) -> dict[str, object] | None:
        rows = self._rows("SELECT * FROM opportunity_records WHERE id=?", (opportunity_id,))
        return rows[0] if rows else None

    def opportunity_summary(self, trading_date_et: str) -> dict[str, object]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                """
                SELECT COUNT(*) AS observations,
                       SUM(CASE WHEN decision_state='ENTERED' THEN 1 ELSE 0 END) AS entered,
                       SUM(CASE WHEN decision_state='ARMED' THEN 1 ELSE 0 END) AS armed,
                       SUM(CASE WHEN decision_state IN ('REJECTED','WATCH','WAIT','BLOCKED') THEN 1 ELSE 0 END) AS rejected,
                       SUM(CASE WHEN shadow_action='SHADOW_ENTERED' THEN 1 ELSE 0 END) AS shadow_entries,
                       SUM(CASE WHEN reentry_attempt=1 THEN 1 ELSE 0 END) AS reentry_attempts,
                       AVG(call_alignment) AS avg_call,
                       AVG(put_alignment) AS avg_put
                FROM opportunity_records WHERE trading_date_et=?
                """,
                (trading_date_et,),
            ).fetchone()
        return dict(row) if row is not None else {}

    def missed_opportunities(
        self,
        trading_date_et: str,
        *,
        horizon_minutes: int = 15,
        minimum_mfe_percent: float = 0.20,
    ) -> list[dict[str, object]]:
        if horizon_minutes not in {5, 10, 15, 30}:
            raise ValueError("horizon_minutes must be one of 5, 10, 15, 30")
        mfe_col = f"future_mfe_{horizon_minutes}m"
        return_col = f"future_return_{horizon_minutes}m"
        mae_col = f"future_mae_{horizon_minutes}m"
        return self._rows(
            f"""
            SELECT id, observed_at, qqq_price, decision_state, opportunity_side,
                   grade, call_alignment, put_alignment, best_setup,
                   best_setup_state, regime_name, {return_col} AS future_return,
                   {mfe_col} AS future_mfe, {mae_col} AS future_mae,
                   paper_message
            FROM opportunity_records
            WHERE trading_date_et=?
              AND decision_state NOT IN ('ENTERED','MANAGING','PAUSED')
              AND {mfe_col} IS NOT NULL
              AND {mfe_col}>=?
            ORDER BY {mfe_col} DESC, observed_at ASC
            """,
            (trading_date_et, minimum_mfe_percent),
        )

    def reset_paper_trading(self) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM paper_trade_marks")
            connection.execute("DELETE FROM paper_events")
            connection.execute("DELETE FROM paper_trades")
            connection.execute("DELETE FROM shadow_events")
            connection.execute("DELETE FROM shadow_trades")

    def _rows(self, sql: str, parameters: tuple[Any, ...]) -> list[dict[str, object]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]


def _row_to_shadow_trade(row: sqlite3.Row) -> ShadowTrade:
    metadata_raw = row["metadata_json"] if "metadata_json" in row.keys() else "{}"
    try:
        metadata = json.loads(str(metadata_raw or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        metadata = {}
    return ShadowTrade(
        id=int(row["id"]),
        status=str(row["status"]),
        signal_key=str(row["signal_key"]),
        side=str(row["side"]),
        setup_name=str(row["setup_name"]),
        regime_name=str(row["regime_name"]),
        regime_confidence=float(row["regime_confidence"] or 0.0),
        option_symbol=str(row["option_symbol"]),
        option_description=str(row["option_description"]),
        strike=float(row["strike"]),
        expiration_date=str(row["expiration_date"]),
        days_to_expiration=int(row["days_to_expiration"]),
        quantity=int(row["quantity"]),
        opened_at=datetime.fromisoformat(str(row["opened_at"])),
        closed_at=None if row["closed_at"] is None else datetime.fromisoformat(str(row["closed_at"])),
        trading_date_et=str(row["trading_date_et"]),
        entry_underlying_price=float(row["entry_underlying_price"]),
        exit_underlying_price=None if row["exit_underlying_price"] is None else float(row["exit_underlying_price"]),
        entry_option_price=float(row["entry_option_price"]),
        exit_option_price=None if row["exit_option_price"] is None else float(row["exit_option_price"]),
        initial_stop_option_price=float(row["initial_stop_option_price"]),
        current_stop_option_price=float(row["current_stop_option_price"]),
        highest_option_bid=float(row["highest_option_bid"]),
        lowest_option_bid=float(row["lowest_option_bid"]),
        entry_fee=float(row["entry_fee"] or 0.0),
        exit_fee=None if row["exit_fee"] is None else float(row["exit_fee"]),
        realized_pnl=None if row["realized_pnl"] is None else float(row["realized_pnl"]),
        entry_reason=str(row["entry_reason"]),
        exit_reason=None if row["exit_reason"] is None else str(row["exit_reason"]),
        last_option_bid=None if row["last_option_bid"] is None else float(row["last_option_bid"]),
        last_option_ask=None if row["last_option_ask"] is None else float(row["last_option_ask"]),
        last_quote_at=None if row["last_quote_at"] is None else datetime.fromisoformat(str(row["last_quote_at"])),
        metadata=metadata if isinstance(metadata, dict) else {},
    )


def _as_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _count_trailing_losses(rows: list[tuple[Any, ...]]) -> int:
    count = 0
    for row in rows:
        pnl = float(row[0] or 0.0)
        if pnl >= 0:
            break

        # Newer callers include protection/fee metadata. If the trade had its
        # stop ratcheted to fee-adjusted breakeven and the final loss is no
        # larger than the actual round-trip commission envelope, classify it
        # as neutral for loss-streak purposes. This prevents a -$0.60 fee-only
        # outcome from masquerading as a failed setup.
        if len(row) >= 4:
            moved_to_breakeven = bool(row[1])
            entry_fee = max(0.0, float(row[2] or 0.0))
            exit_fee = max(0.0, float(row[3] or 0.0))
            fee_envelope = entry_fee + exit_fee
            if moved_to_breakeven and pnl >= -(fee_envelope + 0.01):
                break

        count += 1
    return count


def _row_to_paper_trade(row: sqlite3.Row) -> PaperTrade:
    return PaperTrade(
        id=int(row["id"]),
        status=str(row["status"]),
        side=str(row["side"]),
        option_symbol=str(row["option_symbol"]),
        option_description=str(row["option_description"]),
        strike=float(row["strike"]),
        expiration_date=str(row["expiration_date"]),
        days_to_expiration=int(row["days_to_expiration"]),
        quantity=int(row["quantity"]),
        opened_at=datetime.fromisoformat(str(row["opened_at"])),
        closed_at=None if row["closed_at"] is None else datetime.fromisoformat(str(row["closed_at"])),
        trading_date_et=str(row["trading_date_et"]),
        trading_week_et=str(row["trading_week_et"]),
        entry_underlying_price=float(row["entry_underlying_price"]),
        exit_underlying_price=None if row["exit_underlying_price"] is None else float(row["exit_underlying_price"]),
        entry_option_price=float(row["entry_option_price"]),
        exit_option_price=None if row["exit_option_price"] is None else float(row["exit_option_price"]),
        initial_stop_option_price=float(row["initial_stop_option_price"]),
        current_stop_option_price=float(row["current_stop_option_price"]),
        target_option_price=float(row["target_option_price"]),
        highest_option_bid=float(row["highest_option_bid"]),
        lowest_option_bid=float(row["lowest_option_bid"]),
        moved_to_breakeven=bool(row["moved_to_breakeven"]),
        entry_reason=str(row["entry_reason"]),
        exit_reason=None if row["exit_reason"] is None else str(row["exit_reason"]),
        realized_pnl=None if row["realized_pnl"] is None else float(row["realized_pnl"]),
        max_risk_dollars=float(row["max_risk_dollars"]),
        entry_fee=float(row["entry_fee"]),
        exit_fee=None if row["exit_fee"] is None else float(row["exit_fee"]),
        last_option_bid=None if row["last_option_bid"] is None else float(row["last_option_bid"]),
        last_option_ask=None if row["last_option_ask"] is None else float(row["last_option_ask"]),
        last_quote_at=None if row["last_quote_at"] is None else datetime.fromisoformat(str(row["last_quote_at"])),
        structure_kind=None if row["structure_kind"] is None else str(row["structure_kind"]),
        structure_reference_price=None if row["structure_reference_price"] is None else float(row["structure_reference_price"]),
        structure_exit_price=None if row["structure_exit_price"] is None else float(row["structure_exit_price"]),
        structure_confirmed_at=None if row["structure_confirmed_at"] is None else datetime.fromisoformat(str(row["structure_confirmed_at"])),
        setup_name=str(row["setup_name"] or "LEGACY"),
        regime_name=str(row["regime_name"] or "UNCLASSIFIED"),
        regime_confidence=float(row["regime_confidence"] or 0.0),
        defense_score=float(row["defense_score"] or 0.0),
        defense_level=str(row["defense_level"] or "HEALTHY"),
    )


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value
