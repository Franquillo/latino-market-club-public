from __future__ import annotations

import json
import zlib
from typing import Any


_EMPTY_OBJECT = "{}"


def _pack(value: Any) -> bytes:
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return zlib.compress(raw, level=6)


def _unpack(value: bytes | None, fallback: str = _EMPTY_OBJECT) -> str:
    if not value:
        return fallback
    try:
        return zlib.decompress(value).decode("utf-8")
    except Exception:
        return fallback


def apply_v18128_storage_policy(database_cls) -> None:
    """Keep research evidence while eliminating repeated uncompressed payloads."""
    if getattr(database_cls, "_v18128_storage_applied", False):
        return

    original_initialize = database_cls._initialize
    original_record_opportunity = database_cls.record_opportunity
    original_opportunity_detail = database_cls.opportunity_detail

    def _initialize_compact_storage(self) -> None:
        original_initialize(self)
        with self._connect() as connection:
            connection.execute("PRAGMA busy_timeout=30000")
            for table, column in (
                ("market_snapshots", "snapshot_zlib"),
                ("opportunity_records", "gex_zlib"),
                ("opportunity_records", "config_zlib"),
                ("opportunity_records", "market_zlib"),
                ("opportunity_records", "indicators_zlib"),
                ("opportunity_records", "setups_zlib"),
                ("opportunity_records", "option_zlib"),
            ):
                names = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
                if column not in names:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} BLOB")
            names = {str(row[1]) for row in connection.execute("PRAGMA table_info(opportunity_records)")}
            if "market_snapshot_id" not in names:
                connection.execute("ALTER TABLE opportunity_records ADD COLUMN market_snapshot_id INTEGER")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_opportunity_market_snapshot_id "
                "ON opportunity_records(market_snapshot_id)"
            )

    def _record_market_snapshot_compact(self, snapshot) -> None:
        from .database import _jsonable

        packed = _pack(_jsonable(snapshot))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO market_snapshots (
                    collected_at, market_session, ready_for_analysis, qqq_price,
                    qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m, vix_price,
                    option_contract_count, snapshot_json, snapshot_zlib
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)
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
                    packed,
                ),
            )

    def _record_opportunity_compact(self, **kwargs) -> int:
        observed_at = kwargs["observed_at"].isoformat()
        payloads = {
            "gex_zlib": kwargs.get("gex"),
            "config_zlib": kwargs.get("config"),
            "market_zlib": kwargs.get("market"),
            "indicators_zlib": kwargs.get("indicators"),
            "setups_zlib": kwargs.get("setup_assessments"),
            "option_zlib": kwargs.get("option"),
        }
        kwargs["snapshot"] = {}
        kwargs["gex"] = {}
        kwargs["config"] = {}
        kwargs["market"] = {}
        kwargs["indicators"] = {}
        kwargs["setup_assessments"] = []
        kwargs["option"] = {}
        opportunity_id = original_record_opportunity(self, **kwargs)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM market_snapshots WHERE collected_at=? ORDER BY id DESC LIMIT 1",
                (observed_at,),
            ).fetchone()
            connection.execute(
                """
                UPDATE opportunity_records
                SET market_snapshot_id=?, gex_zlib=?, config_zlib=?,
                    market_zlib=?, indicators_zlib=?, setups_zlib=?, option_zlib=?
                WHERE id=?
                """,
                (
                    None if row is None else int(row[0]),
                    _pack(payloads["gex_zlib"]),
                    _pack(payloads["config_zlib"]),
                    _pack(payloads["market_zlib"]),
                    _pack(payloads["indicators_zlib"]),
                    _pack(payloads["setups_zlib"]),
                    _pack(payloads["option_zlib"]),
                    opportunity_id,
                ),
            )
        return opportunity_id

    def _recent_market_snapshot_payloads_compact(self, limit: int = 25):
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT snapshot_json, snapshot_zlib FROM market_snapshots ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        output = []
        for raw, packed in rows:
            text = _unpack(packed, str(raw or _EMPTY_OBJECT)) if packed else str(raw or _EMPTY_OBJECT)
            try:
                value = json.loads(text)
            except Exception:
                continue
            if isinstance(value, dict):
                output.append(value)
        return output

    def _opportunity_detail_compact(self, opportunity_id: int):
        detail = original_opportunity_detail(self, opportunity_id)
        if detail is None:
            return None
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT o.gex_zlib, o.config_zlib, o.market_zlib, o.indicators_zlib,
                       o.setups_zlib, o.option_zlib, o.market_snapshot_id,
                       m.snapshot_json, m.snapshot_zlib
                FROM opportunity_records o
                LEFT JOIN market_snapshots m ON m.id=o.market_snapshot_id
                WHERE o.id=?
                """,
                (opportunity_id,),
            ).fetchone()
        if row is None:
            return detail
        (
            gex_zlib, config_zlib, market_zlib, indicators_zlib,
            setups_zlib, option_zlib, _snapshot_id, snapshot_json, snapshot_zlib,
        ) = row
        if gex_zlib:
            detail["gex_json"] = _unpack(gex_zlib)
        if config_zlib:
            detail["config_json"] = _unpack(config_zlib)
        if market_zlib:
            detail["market_json"] = _unpack(market_zlib)
        if indicators_zlib:
            detail["indicators_json"] = _unpack(indicators_zlib)
        if setups_zlib:
            detail["setup_assessments_json"] = _unpack(setups_zlib, "[]")
        if option_zlib:
            detail["option_json"] = _unpack(option_zlib)
        if snapshot_zlib:
            detail["snapshot_json"] = _unpack(snapshot_zlib, str(snapshot_json or _EMPTY_OBJECT))
        elif snapshot_json and str(detail.get("snapshot_json") or _EMPTY_OBJECT) == _EMPTY_OBJECT:
            detail["snapshot_json"] = str(snapshot_json)
        return detail

    database_cls._initialize = _initialize_compact_storage
    database_cls.record_market_snapshot = _record_market_snapshot_compact
    database_cls.record_opportunity = _record_opportunity_compact
    database_cls.recent_market_snapshot_payloads = _recent_market_snapshot_payloads_compact
    database_cls.opportunity_detail = _opportunity_detail_compact
    database_cls._v18128_storage_applied = True
