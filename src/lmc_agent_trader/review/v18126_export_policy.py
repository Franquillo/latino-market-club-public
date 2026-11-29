from __future__ import annotations

import io
import json
import logging
import time
import zipfile
from datetime import timedelta, timezone
from pathlib import Path

from . import package as _base

logger = logging.getLogger(__name__)


def _utc_sql_timestamp(value) -> str:
    return value.astimezone(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


def _status_controller():
    """Return Streamlit status when running inside Streamlit, otherwise a no-op."""
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx() is None:
            return None
        import streamlit as st
        return st.status("Preparing compact analysis package…", expanded=False)
    except Exception:
        return None


def _status_update(status, label: str, *, state: str | None = None) -> None:
    if status is None:
        return
    try:
        kwargs = {"label": label}
        if state is not None:
            kwargs["state"] = state
        status.update(**kwargs)
    except Exception:
        pass


def _load_review_data_fast(database, start_date, end_date):
    """Range-bounded Review Center loader.

    The legacy exporter scanned all risk decisions and all unlinked paper events,
    then filtered them in Python. That work grew with the lifetime of the database.
    v1.8.12.6 keeps those reads bounded to the requested range and relies on the
    reporting indexes installed by the storage hotfix.
    """
    start_text = start_date.isoformat()
    end_text = end_date.isoformat()
    utc_start, utc_end = _base._utc_bounds(start_date, end_date)

    with database._connect() as connection:
        connection.row_factory = _base._dict_factory
        managed = connection.execute(
            "SELECT * FROM paper_trades WHERE trading_date_et BETWEEN ? AND ? ORDER BY opened_at, id",
            (start_text, end_text),
        ).fetchall()
        trade_ids = [int(row["id"]) for row in managed]
        post_exit_quotes = _base._rows_for_ids(
            connection, "paper_post_exit_quotes", "trade_id", trade_ids, "trade_id, horizon_minutes"
        )
        marks = _base._reduce_trade_marks(_base._rows_for_ids(
            connection, "paper_trade_marks", "trade_id", trade_ids, "marked_at, id"
        ))
        events = _base._rows_for_ids(connection, "paper_events", "trade_id", trade_ids, "created_at, id")

        # Use an indexed, slightly padded UTC window, then retain the original
        # Eastern-range check for exact boundary semantics.
        event_floor = (utc_start - timedelta(days=1)).isoformat()
        event_ceiling = (utc_end + timedelta(days=1)).isoformat()
        unlinked_events = connection.execute(
            """
            SELECT * FROM paper_events
            WHERE trade_id IS NULL AND created_at>=? AND created_at<?
            ORDER BY created_at, id
            """,
            (event_floor, event_ceiling),
        ).fetchall()
        events.extend(
            row for row in unlinked_events
            if _base._timestamp_in_et_range(row.get("created_at"), start_date, end_date)
        )
        events = _base._reduce_event_rows(events, "created_at", "trade_id")

        shadow = connection.execute(
            "SELECT * FROM shadow_trades WHERE trading_date_et BETWEEN ? AND ? ORDER BY opened_at, id",
            (start_text, end_text),
        ).fetchall()
        shadow_ids = [int(row["id"]) for row in shadow]
        shadow_events = _base._reduce_event_rows(
            _base._rows_for_ids(connection, "shadow_events", "shadow_trade_id", shadow_ids, "created_at, id"),
            "created_at",
            "shadow_trade_id",
        )

        compact_columns = ", ".join(_base.OPPORTUNITY_COMPACT_COLUMNS)
        # _reduce_opportunity_rows already performs the one required ordering;
        # avoid making SQLite sort the same dataset first.
        significant_rows = connection.execute(
            f"""
            SELECT {compact_columns} FROM opportunity_records
            WHERE trading_date_et BETWEEN ? AND ?
              AND (
                opportunity_class <> 'OBSERVATION'
                OR decision_state IN ('ENTERED','EXITED','ARMED','WATCH','REJECTED','BLOCKED')
                OR reentry_attempt = 1
              )
            """,
            (start_text, end_text),
        ).fetchall()
        significant = _base._reduce_opportunity_rows(
            significant_rows, _base.OPPORTUNITY_EPISODE_SAMPLE_SECONDS
        )
        reentries = [row for row in significant if int(row.get("reentry_attempt") or 0) == 1]

        all_window_opportunities = _base._load_trade_decision_windows(connection, managed)
        entry_context_rows = _base._load_entry_context_rows(connection, managed)
        configurations = _base._load_configurations(connection, start_text, end_text)

        agent_rows = connection.execute(
            "SELECT * FROM agent_decisions WHERE created_at>=? AND created_at<? ORDER BY created_at, id",
            (utc_start.isoformat(), utc_end.isoformat()),
        ).fetchall()
        agent_decisions = _base._reduce_agent_decisions(agent_rows, _base._trade_windows(managed))

        market_snapshots = _base._load_market_snapshot_samples(
            connection, utc_start, utc_end, _base._trade_windows(managed)
        )

        signal_rows = connection.execute(
            "SELECT * FROM strategy_signals WHERE created_at>=? AND created_at<? ORDER BY created_at, id",
            (utc_start.isoformat(), utc_end.isoformat()),
        ).fetchall()
        strategy_signals = _base._reduce_generic_time_series(
            signal_rows, "created_at", ("action", "confidence", "reason"), 60
        )

        # risk_decisions uses SQLite CURRENT_TIMESTAMP (UTC, no offset). Filter
        # directly in SQLite instead of reading the entire lifetime table.
        risk_rows = connection.execute(
            """
            SELECT * FROM risk_decisions
            WHERE created_at>=? AND created_at<?
            ORDER BY created_at, id
            """,
            (_utc_sql_timestamp(utc_start), _utc_sql_timestamp(utc_end)),
        ).fetchall()
        risk_decisions = _base._reduce_generic_time_series(
            risk_rows, "created_at", ("approved", "reasons_json"), 60
        )

    return {
        "managed_trades": managed,
        "post_exit_quotes": post_exit_quotes,
        "paper_marks": marks,
        "paper_events": events,
        "shadow_trades": shadow,
        "shadow_events": shadow_events,
        "significant_opportunities": significant,
        "reentry_attempts": reentries,
        "trade_decision_windows": all_window_opportunities,
        "entry_context_rows": entry_context_rows,
        "configurations": configurations,
        "agent_decisions": agent_decisions,
        "market_snapshots": market_snapshots,
        "strategy_signals": strategy_signals,
        "risk_decisions": risk_decisions,
    }


def build_complete_review_package(database, project_root: Path, start_date, end_date):
    """v1.8.12.6 range-bounded, observable compact package builder."""
    started = time.perf_counter()
    timings: dict[str, float] = {}
    status = _status_controller()

    def phase(name: str, label: str, fn):
        _status_update(status, label)
        before = time.perf_counter()
        result = fn()
        timings[name] = round(time.perf_counter() - before, 3)
        logger.info("Review package phase %s finished in %.3fs", name, timings[name])
        return result

    try:
        _base._validate_range(start_date, end_date)
        preview = phase(
            "preview",
            "1/5 Checking selected range…",
            lambda: _base.preview_review_range(database, start_date, end_date),
        )
        data = phase(
            "load_database",
            "2/5 Loading only the selected database range…",
            lambda: _load_review_data_fast(database, start_date, end_date),
        )
        risk_config = _base._load_json_file(project_root / "config" / "risk.json")
        simulation_config = _base._load_json_file(project_root / "config" / "simulation.json")
        derived = phase(
            "derive_evidence",
            "3/5 Building trade evidence and reports…",
            lambda: _base._derive_trade_evidence(
                data, risk_config=risk_config, simulation_config=simulation_config
            ),
        )

        def _write_zip():
            buffer = io.BytesIO()
            # Level 6 materially reduces CPU versus 9 while retaining compact output.
            with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                root = f"LMC_Analysis_{start_date.isoformat()}_to_{end_date.isoformat()}"
                _base._write_text(archive, f"{root}/README.txt", _base._readme_text(start_date, end_date))
                _base._write_text(archive, f"{root}/summary.html", _base._summary_html(start_date, end_date, data, derived))
                _base._write_json(archive, f"{root}/manifest.json", _base._manifest(start_date, end_date, data, derived))

                _base._write_csv(archive, f"{root}/01_managed_trades.csv", data["managed_trades"])
                _base._write_csv(archive, f"{root}/02_trade_evidence_summary.csv", derived["trade_summaries"])
                _base._write_csv(archive, f"{root}/03_entry_snapshots.csv", derived["entry_snapshots"])
                _base._write_csv(archive, f"{root}/04_trade_decision_windows.csv", data["trade_decision_windows"])
                _base._write_csv(archive, f"{root}/05_trade_timeline.csv", derived["trade_timelines"])
                _base._write_csv(archive, f"{root}/06_trade_events.csv", data["paper_events"])
                _base._write_csv(archive, f"{root}/07_post_exit_analysis.csv", derived["post_exit"])
                _base._write_csv(archive, f"{root}/08_shadow_trades.csv", data["shadow_trades"])
                _base._write_csv(archive, f"{root}/08b_managed_compatible_shadow.csv", derived["managed_compatible_shadow"])
                _base._write_csv(archive, f"{root}/09_shadow_events.csv", data["shadow_events"])
                _base._write_csv(archive, f"{root}/10_qualified_and_rejected_opportunities.csv", data["significant_opportunities"])
                _base._write_csv(archive, f"{root}/11_reentry_attempts.csv", data["reentry_attempts"])
                _base._write_csv(archive, f"{root}/12_system_health.csv", derived["system_health"])
                _base._write_csv(archive, f"{root}/13_agent_decisions.csv", data["agent_decisions"])
                _base._write_csv(archive, f"{root}/14_market_snapshots.csv", data["market_snapshots"])
                _base._write_csv(archive, f"{root}/15_strategy_signals.csv", data["strategy_signals"])
                _base._write_csv(archive, f"{root}/16_risk_decisions.csv", data["risk_decisions"])

                for config_hash, config_payload in derived["configurations"].items():
                    safe_hash = _base._safe_name(config_hash or "unknown")
                    _base._write_json(archive, f"{root}/configurations/used_{safe_hash}.json", config_payload)
                for config_file in sorted((project_root / "config").glob("*.json")):
                    try:
                        payload = json.loads(config_file.read_text())
                    except Exception:
                        continue
                    _base._write_json(archive, f"{root}/configurations/current_{config_file.name}", payload)

                for report in derived["trade_reports"]:
                    _base._write_text(
                        archive,
                        f"{root}/trade_reports/trade_{int(report['trade_id'])}_review.html",
                        str(report["html"]),
                    )

                # Self-diagnostics make future stalls measurable instead of mysterious.
                diagnostic = dict(timings)
                diagnostic["compression_level"] = 6
                diagnostic["managed_trades"] = len(data["managed_trades"])
                diagnostic["shadow_trades"] = len(data["shadow_trades"])
                diagnostic["significant_opportunities_exported"] = len(data["significant_opportunities"])
                _base._write_json(archive, f"{root}/export_timings.json", diagnostic)
            return buffer.getvalue()

        payload = phase("write_zip", "4/5 Writing and compressing ZIP…", _write_zip)
        if len(payload) > _base.MAX_ANALYSIS_PACKAGE_BYTES:
            raise ValueError(
                "The compact analysis package still exceeds 450 MB. "
                "Choose a shorter date range; the app will not create an upload that exceeds the safety limit."
            )

        timings["total"] = round(time.perf_counter() - started, 3)
        _status_update(status, f"5/5 Package ready in {timings['total']:.1f}s", state="complete")
        logger.info("Review package completed in %.3fs", timings["total"])
        file_name = f"LMC_Analysis_{start_date.isoformat()}_to_{end_date.isoformat()}.zip"
        return _base.ReviewPackageResult(file_name=file_name, payload=payload, preview=preview)
    except Exception:
        _status_update(status, "Package generation failed — error details are shown below.", state="error")
        logger.exception("Review package generation failed")
        raise
