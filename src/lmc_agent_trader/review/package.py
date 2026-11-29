from __future__ import annotations

import csv
import html
import io
import json
import math
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import mean
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from ..formatting import format_display_value, format_money, format_percent, human_date, human_datetime
from ..market_clock import EASTERN, as_eastern
from ..storage import Database


# The upload package is intentionally compact. Large raw snapshot/config blobs remain
# in the local SQLite journal, but are never repeated in date-range exports.
MAX_ANALYSIS_PACKAGE_BYTES = 450 * 1024 * 1024
TRADE_WINDOW_SAMPLE_SECONDS = 10
OPPORTUNITY_EPISODE_SAMPLE_SECONDS = 60
MARKET_BACKGROUND_SAMPLE_SECONDS = 60
MARKET_TRADE_SAMPLE_SECONDS = 10

OPPORTUNITY_COMPACT_COLUMNS = (
    "id", "observed_at", "trading_date_et", "market_session", "qqq_price",
    "decision_state", "opportunity_side", "action", "grade", "confidence",
    "call_alignment", "put_alignment", "selected_contract", "selected_setup",
    "best_setup", "best_setup_state", "best_setup_score", "regime_name",
    "regime_confidence", "paper_action", "paper_message", "open_trade_id",
    "opportunity_class", "shadow_action", "shadow_trade_ids_json",
    "reentry_attempt", "app_version", "active_profile", "config_hash",
    "reasons_json", "blockers_json", "hard_failures_json",
    "setup_assessments_json", "future_return_5m", "future_mfe_5m",
    "future_mae_5m", "future_return_10m", "future_mfe_10m",
    "future_mae_10m", "future_return_15m", "future_mfe_15m",
    "future_mae_15m", "future_return_30m", "future_mfe_30m",
    "future_mae_30m",
)
ENTRY_CONTEXT_COLUMNS = OPPORTUNITY_COMPACT_COLUMNS + (
    "indicators_json", "market_json", "gex_json", "option_json",
)


@dataclass(frozen=True)
class ReviewRangePreview:
    start_date: date
    end_date: date
    managed_trades: int
    shadow_trades: int
    significant_opportunities: int
    trading_sessions: int


@dataclass(frozen=True)
class ReviewPackageResult:
    file_name: str
    payload: bytes
    preview: ReviewRangePreview


def preview_review_range(database: Database, start_date: date, end_date: date) -> ReviewRangePreview:
    _validate_range(start_date, end_date)
    start_text = start_date.isoformat()
    end_text = end_date.isoformat()
    with database._connect() as connection:  # Internal reporting uses the same read-only-safe SQLite connection helper.
        managed = int(connection.execute(
            "SELECT COUNT(*) FROM paper_trades WHERE trading_date_et BETWEEN ? AND ?",
            (start_text, end_text),
        ).fetchone()[0])
        shadow = int(connection.execute(
            "SELECT COUNT(*) FROM shadow_trades WHERE trading_date_et BETWEEN ? AND ?",
            (start_text, end_text),
        ).fetchone()[0])
        significant = int(connection.execute(
            """
            SELECT COUNT(*) FROM opportunity_records
            WHERE trading_date_et BETWEEN ? AND ?
              AND (
                opportunity_class <> 'OBSERVATION'
                OR decision_state IN ('ENTERED','EXITED','ARMED','WATCH','REJECTED','BLOCKED')
                OR reentry_attempt = 1
              )
            """,
            (start_text, end_text),
        ).fetchone()[0])
        sessions = int(connection.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT trading_date_et FROM paper_trades WHERE trading_date_et BETWEEN ? AND ?
                UNION
                SELECT trading_date_et FROM shadow_trades WHERE trading_date_et BETWEEN ? AND ?
                UNION
                SELECT trading_date_et FROM opportunity_records WHERE trading_date_et BETWEEN ? AND ?
            )
            """,
            (start_text, end_text, start_text, end_text, start_text, end_text),
        ).fetchone()[0])
    return ReviewRangePreview(start_date, end_date, managed, shadow, significant, sessions)


def available_review_dates(database: Database) -> tuple[date | None, date | None]:
    with database._connect() as connection:
        row = connection.execute(
            """
            SELECT MIN(day_value), MAX(day_value) FROM (
                SELECT trading_date_et AS day_value FROM paper_trades
                UNION ALL SELECT trading_date_et FROM shadow_trades
                UNION ALL SELECT trading_date_et FROM opportunity_records
            )
            """
        ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None, None
    return date.fromisoformat(str(row[0])), date.fromisoformat(str(row[1]))



def recorded_review_dates(database: Database, limit: int = 500) -> list[date]:
    with database._connect() as connection:
        rows = connection.execute(
            """
            SELECT day_value FROM (
                SELECT trading_date_et AS day_value FROM paper_trades
                UNION SELECT trading_date_et FROM shadow_trades
                UNION SELECT trading_date_et FROM opportunity_records
            )
            WHERE day_value IS NOT NULL AND day_value <> ''
            ORDER BY day_value DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [date.fromisoformat(str(row[0])) for row in rows]

def build_complete_review_package(
    database: Database,
    project_root: Path,
    start_date: date,
    end_date: date,
) -> ReviewPackageResult:
    """Build one compact, upload-ready ZIP with all evidence needed for review.

    Full-frequency snapshot/config blobs stay in the local SQLite database. The export
    keeps exact entry evidence, meaningful state changes, trade-centered samples and
    low-frequency background context without duplicating multi-megabyte JSON payloads.
    """
    _validate_range(start_date, end_date)
    preview = preview_review_range(database, start_date, end_date)
    data = _load_review_data(database, start_date, end_date)
    risk_config = _load_json_file(project_root / "config" / "risk.json")
    simulation_config = _load_json_file(project_root / "config" / "simulation.json")
    derived = _derive_trade_evidence(data, risk_config=risk_config, simulation_config=simulation_config)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        root = f"LMC_Analysis_{start_date.isoformat()}_to_{end_date.isoformat()}"
        _write_text(archive, f"{root}/README.txt", _readme_text(start_date, end_date))
        _write_text(archive, f"{root}/summary.html", _summary_html(start_date, end_date, data, derived))
        _write_json(archive, f"{root}/manifest.json", _manifest(start_date, end_date, data, derived))

        _write_csv(archive, f"{root}/01_managed_trades.csv", data["managed_trades"])
        _write_csv(archive, f"{root}/02_trade_evidence_summary.csv", derived["trade_summaries"])
        _write_csv(archive, f"{root}/03_entry_snapshots.csv", derived["entry_snapshots"])
        _write_csv(archive, f"{root}/04_trade_decision_windows.csv", data["trade_decision_windows"])
        _write_csv(archive, f"{root}/05_trade_timeline.csv", derived["trade_timelines"])
        _write_csv(archive, f"{root}/06_trade_events.csv", data["paper_events"])
        _write_csv(archive, f"{root}/07_post_exit_analysis.csv", derived["post_exit"])
        _write_csv(archive, f"{root}/08_shadow_trades.csv", data["shadow_trades"])
        _write_csv(archive, f"{root}/08b_managed_compatible_shadow.csv", derived["managed_compatible_shadow"])
        _write_csv(archive, f"{root}/09_shadow_events.csv", data["shadow_events"])
        _write_csv(archive, f"{root}/10_qualified_and_rejected_opportunities.csv", data["significant_opportunities"])
        _write_csv(archive, f"{root}/11_reentry_attempts.csv", data["reentry_attempts"])
        _write_csv(archive, f"{root}/12_system_health.csv", derived["system_health"])
        _write_csv(archive, f"{root}/13_agent_decisions.csv", data["agent_decisions"])
        _write_csv(archive, f"{root}/14_market_snapshots.csv", data["market_snapshots"])
        _write_csv(archive, f"{root}/15_strategy_signals.csv", data["strategy_signals"])
        _write_csv(archive, f"{root}/16_risk_decisions.csv", data["risk_decisions"])

        for config_hash, config_payload in derived["configurations"].items():
            safe_hash = _safe_name(config_hash or "unknown")
            _write_json(archive, f"{root}/configurations/used_{safe_hash}.json", config_payload)
        for config_file in sorted((project_root / "config").glob("*.json")):
            try:
                payload = json.loads(config_file.read_text())
            except Exception:
                continue
            _write_json(archive, f"{root}/configurations/current_{config_file.name}", payload)

        for report in derived["trade_reports"]:
            _write_text(
                archive,
                f"{root}/trade_reports/trade_{int(report['trade_id'])}_review.html",
                str(report["html"]),
            )

    payload = buffer.getvalue()
    if len(payload) > MAX_ANALYSIS_PACKAGE_BYTES:
        raise ValueError(
            "The compact analysis package still exceeds 450 MB. "
            "Choose a shorter date range; the app will not create an upload that exceeds the safety limit."
        )
    file_name = f"LMC_Analysis_{start_date.isoformat()}_to_{end_date.isoformat()}.zip"
    return ReviewPackageResult(file_name=file_name, payload=payload, preview=preview)


def _load_review_data(database: Database, start_date: date, end_date: date) -> dict[str, Any]:
    start_text = start_date.isoformat()
    end_text = end_date.isoformat()
    utc_start, utc_end = _utc_bounds(start_date, end_date)

    with database._connect() as connection:
        connection.row_factory = _dict_factory
        managed = connection.execute(
            "SELECT * FROM paper_trades WHERE trading_date_et BETWEEN ? AND ? ORDER BY opened_at, id",
            (start_text, end_text),
        ).fetchall()
        trade_ids = [int(row["id"]) for row in managed]
        post_exit_quotes = _rows_for_ids(
            connection, "paper_post_exit_quotes", "trade_id", trade_ids, "trade_id, horizon_minutes"
        )

        marks = _reduce_trade_marks(_rows_for_ids(
            connection, "paper_trade_marks", "trade_id", trade_ids, "marked_at, id"
        ))
        events = _rows_for_ids(connection, "paper_events", "trade_id", trade_ids, "created_at, id")
        unlinked_events = connection.execute(
            "SELECT * FROM paper_events WHERE trade_id IS NULL ORDER BY created_at, id"
        ).fetchall()
        events.extend(
            row for row in unlinked_events
            if _timestamp_in_et_range(row.get("created_at"), start_date, end_date)
        )
        events = _reduce_event_rows(events, "created_at", "trade_id")

        shadow = connection.execute(
            "SELECT * FROM shadow_trades WHERE trading_date_et BETWEEN ? AND ? ORDER BY opened_at, id",
            (start_text, end_text),
        ).fetchall()
        shadow_ids = [int(row["id"]) for row in shadow]
        shadow_events = _reduce_event_rows(
            _rows_for_ids(connection, "shadow_events", "shadow_trade_id", shadow_ids, "created_at, id"),
            "created_at",
            "shadow_trade_id",
        )

        compact_columns = ", ".join(OPPORTUNITY_COMPACT_COLUMNS)
        significant_rows = connection.execute(
            f"""
            SELECT {compact_columns} FROM opportunity_records
            WHERE trading_date_et BETWEEN ? AND ?
              AND (
                opportunity_class <> 'OBSERVATION'
                OR decision_state IN ('ENTERED','EXITED','ARMED','WATCH','REJECTED','BLOCKED')
                OR reentry_attempt = 1
              )
            ORDER BY observed_at, id
            """,
            (start_text, end_text),
        ).fetchall()
        significant = _reduce_opportunity_rows(significant_rows, OPPORTUNITY_EPISODE_SAMPLE_SECONDS)
        reentries = [row for row in significant if int(row.get("reentry_attempt") or 0) == 1]

        all_window_opportunities = _load_trade_decision_windows(connection, managed)
        entry_context_rows = _load_entry_context_rows(connection, managed)
        configurations = _load_configurations(connection, start_text, end_text)

        agent_rows = connection.execute(
            "SELECT * FROM agent_decisions WHERE created_at>=? AND created_at<? ORDER BY created_at, id",
            (utc_start.isoformat(), utc_end.isoformat()),
        ).fetchall()
        agent_decisions = _reduce_agent_decisions(agent_rows, _trade_windows(managed))

        market_snapshots = _load_market_snapshot_samples(
            connection, utc_start, utc_end, _trade_windows(managed)
        )

        signal_rows = connection.execute(
            "SELECT * FROM strategy_signals WHERE created_at>=? AND created_at<? ORDER BY created_at, id",
            (utc_start.isoformat(), utc_end.isoformat()),
        ).fetchall()
        strategy_signals = _reduce_generic_time_series(
            signal_rows, "created_at", ("action", "confidence", "reason"), 60
        )
        # risk_decisions.created_at is SQLite CURRENT_TIMESTAMP text rather than ISO-8601
        # with an offset, so filter in Python instead of relying on lexical SQL comparison.
        risk_rows = connection.execute("SELECT * FROM risk_decisions ORDER BY id").fetchall()
        risk_rows = [
            row for row in risk_rows
            if _timestamp_in_utc_range(row.get("created_at"), utc_start, utc_end)
        ]
        risk_decisions = _reduce_generic_time_series(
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


def _derive_trade_evidence(
    data: dict[str, list[dict[str, Any]]],
    *,
    risk_config: dict[str, Any] | None = None,
    simulation_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    marks_by_trade: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in data["paper_marks"]:
        marks_by_trade[int(row["trade_id"])].append(row)
    events_by_trade: dict[int, list[dict[str, Any]]] = defaultdict(list)
    post_quotes_by_trade: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in data.get("post_exit_quotes", []):
        post_quotes_by_trade[int(row["trade_id"])].append(row)
    for row in data["paper_events"]:
        if row.get("trade_id") is not None:
            events_by_trade[int(row["trade_id"])].append(row)

    opportunities = data["trade_decision_windows"]
    entry_context_rows = data["entry_context_rows"]
    opportunities_by_trade: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for trade in data["managed_trades"]:
        trade_id = int(trade["id"])
        opened = _parse_datetime(trade.get("opened_at"))
        closed = _parse_datetime(trade.get("closed_at")) or opened
        if opened is None:
            continue
        for row in opportunities:
            stamp = _parse_datetime(row.get("observed_at"))
            if stamp is None:
                continue
            linked = row.get("open_trade_id") is not None and int(row["open_trade_id"]) == trade_id
            if linked or opened - timedelta(minutes=20) <= stamp <= closed + timedelta(minutes=15):
                opportunities_by_trade[trade_id].append(row)

    trade_summaries: list[dict[str, Any]] = []
    entry_snapshots: list[dict[str, Any]] = []
    timelines: list[dict[str, Any]] = []
    post_exit_rows: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    configurations: dict[str, Any] = dict(data.get("configurations", {}))

    for trade in data["managed_trades"]:
        trade_id = int(trade["id"])
        marks = marks_by_trade.get(trade_id, [])
        window = opportunities_by_trade.get(trade_id, [])
        entry_snapshot = _select_entry_snapshot(trade, entry_context_rows)
        if entry_snapshot is not None:
            snapshot_row = _entry_snapshot_export(entry_snapshot)
            snapshot_row["trade_id"] = trade_id
            entry_snapshots.append(snapshot_row)

        summary = _trade_summary(trade, marks, entry_snapshot)
        trade_summaries.append(summary)
        post = _post_exit_analysis(trade, window, post_quotes_by_trade.get(trade_id, []))
        post_exit_rows.append(post)
        for mark in marks:
            timelines.append(_timeline_row(trade, mark))
        reports.append({
            "trade_id": trade_id,
            "html": _trade_report_html(trade, summary, entry_snapshot, marks, events_by_trade.get(trade_id, []), window, post),
        })

    return {
        "trade_summaries": trade_summaries,
        "entry_snapshots": entry_snapshots,
        "trade_timelines": timelines,
        "post_exit": post_exit_rows,
        "trade_reports": reports,
        "configurations": configurations,
        "system_health": _system_health_rows(data),
        "managed_compatible_shadow": _managed_compatible_shadow_rows(
            data.get("shadow_trades", []),
            risk_config or {},
            simulation_config or {},
        ),
    }


def _managed_compatible_shadow_rows(
    rows: list[dict[str, Any]],
    risk: dict[str, Any],
    simulation: dict[str, Any],
) -> list[dict[str, Any]]:
    """Filter raw shadow episodes into a realistically executable counterfactual.

    Raw shadow remains intentionally unlimited. This derived view applies one
    position at a time, cooldown, managed daily count, daily loss/consecutive
    loss limits and Green Day Protection, while deliberately *not* applying
    anti-chase. It therefore answers: what might the managed engine have done
    if these same tactical signals were executable without the anti-chase veto?
    """
    ordered = sorted(rows, key=lambda row: (str(row.get("opened_at") or ""), int(row.get("id") or 0)))
    output: list[dict[str, Any]] = []
    states: dict[str, dict[str, Any]] = {}
    cooldown = int(simulation.get("minimum_minutes_between_trades", 5))
    managed_limit = int(simulation.get("managed_daily_trade_limit", risk.get("max_trades_per_day", 25)))
    consecutive_enabled = bool(risk.get("consecutive_loss_shutdown_enabled", True))
    max_consecutive = int(risk.get("max_consecutive_losses", 3))
    max_daily_loss = float(risk.get("max_daily_loss_dollars", 300.0))
    green_enabled = bool(risk.get("green_day_protection_enabled", True))
    green_activation = float(risk.get("green_day_activation_pnl_dollars", 300.0))
    green_activation_r = float(risk.get("green_day_activation_single_trade_r", 3.0))
    green_max_losses = int(risk.get("green_day_max_losses_since_peak", 3))
    green_min_peak = float(risk.get("green_day_min_peak_pnl_for_giveback", green_activation))
    green_giveback = float(risk.get("green_day_max_peak_giveback_fraction", 0.30))

    for raw in ordered:
        row = dict(raw)
        day = str(row.get("trading_date_et") or "UNKNOWN")
        state = states.setdefault(day, {
            "pnl": 0.0, "peak": 0.0, "losses_since_peak": 0, "consecutive_losses": 0,
            "best_trade_r": 0.0, "selected": 0, "next_allowed": None,
        })
        opened = _parse_datetime(row.get("opened_at"))
        closed = _parse_datetime(row.get("closed_at"))
        pnl = _float(row.get("realized_pnl"), none_if_missing=True)
        reason = "SELECTED"

        if str(row.get("status") or "") != "CLOSED" or opened is None or closed is None or pnl is None:
            reason = "Incomplete/open shadow episode"
        elif state["next_allowed"] is not None and opened < state["next_allowed"]:
            reason = "One-position/cooldown compatibility block"
        elif state["selected"] >= managed_limit:
            reason = f"Managed daily safety ceiling reached ({managed_limit})"
        elif consecutive_enabled and state["consecutive_losses"] >= max_consecutive:
            reason = f"Daily consecutive-loss shutdown reached ({max_consecutive})"
        elif state["pnl"] <= -max_daily_loss:
            reason = "Daily loss limit reached"
        else:
            green_active = green_enabled and (state["peak"] >= green_activation or state["best_trade_r"] >= green_activation_r)
            if green_active and state["losses_since_peak"] >= green_max_losses:
                reason = f"Green Day Protection: {green_max_losses} losses since P&L peak"
            elif green_active and state["peak"] >= green_min_peak and state["peak"] > 0 and (state["peak"] - state["pnl"]) / state["peak"] >= green_giveback - 1e-9:
                reason = "Green Day Protection: peak-P&L giveback limit reached"

        selected = reason == "SELECTED"
        if selected:
            entry = _float(row.get("entry_option_price"))
            stop = _float(row.get("initial_stop_option_price"))
            quantity = int(row.get("quantity") or 1)
            entry_fee = _float(row.get("entry_fee"))
            estimated_round_trip_fees = entry_fee * 2.0
            planned_risk = max(0.01, (entry - stop) * 100.0 * quantity + estimated_round_trip_fees)
            trade_r = pnl / planned_risk
            state["selected"] += 1
            state["pnl"] = round(state["pnl"] + pnl, 2)
            state["best_trade_r"] = max(state["best_trade_r"], trade_r)
            if pnl < 0:
                state["consecutive_losses"] += 1
            else:
                state["consecutive_losses"] = 0
            if state["pnl"] > state["peak"] + 1e-9:
                state["peak"] = state["pnl"]
                state["losses_since_peak"] = 0
            elif state["peak"] > 0 and pnl < 0:
                state["losses_since_peak"] += 1
            state["next_allowed"] = closed + timedelta(minutes=cooldown)

        row.update({
            "managed_compatible_selected": selected,
            "managed_compatible_reason": reason,
            "managed_compatible_running_pnl": round(state["pnl"], 2),
            "managed_compatible_daily_peak_pnl": round(state["peak"], 2),
            "managed_compatible_losses_since_peak": int(state["losses_since_peak"]),
            "managed_compatible_consecutive_losses": int(state["consecutive_losses"]),
            "managed_compatible_selected_count": int(state["selected"]),
            "counterfactual_note": "Anti-chase intentionally omitted; one-position/cooldown/daily risk/Green Day rules applied.",
        })
        output.append(row)
    return output


def _trade_summary(
    trade: dict[str, Any],
    marks: list[dict[str, Any]],
    entry_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    quantity = int(trade.get("quantity") or 0)
    entry = _float(trade.get("entry_option_price"))
    exit_price = _float(trade.get("exit_option_price"))
    high = _float(trade.get("highest_option_bid"))
    low = _float(trade.get("lowest_option_bid"))
    realized = _float(trade.get("realized_pnl"))
    max_risk = _float(trade.get("max_risk_dollars"))
    entry_fee = _float(trade.get("entry_fee"))
    exit_fee = _float(trade.get("exit_fee"))
    mfe = round((high - entry) * 100.0 * quantity - entry_fee, 2) if high and entry else 0.0
    mae = round((low - entry) * 100.0 * quantity - entry_fee, 2) if low and entry else 0.0
    giveback = round(max(0.0, mfe - realized), 2) if realized is not None else None
    opened = _parse_datetime(trade.get("opened_at"))
    closed = _parse_datetime(trade.get("closed_at"))
    held_minutes = None
    if opened is not None and closed is not None:
        held_minutes = round((closed - opened).total_seconds() / 60.0, 2)
    metadata = _json_load(trade.get("metadata_json"), {})
    entry_market = _json_load(entry_snapshot.get("market_json"), {}) if entry_snapshot else {}
    entry_option = _json_load(entry_snapshot.get("option_json"), {}) if entry_snapshot else {}
    components = entry_market.get("decision_components", {}) if isinstance(entry_market, dict) else {}
    selected_side = str(trade.get("side") or "")
    selected_candidate = entry_option.get("call_candidate" if selected_side == "CALL" else "put_candidate") if isinstance(entry_option, dict) else None
    selected_candidate = selected_candidate if isinstance(selected_candidate, dict) else {}
    return {
        "trade_id": int(trade["id"]),
        "status": trade.get("status"),
        "side": selected_side,
        "setup_name": trade.get("setup_name"),
        "regime_name": trade.get("regime_name"),
        "regime_confidence": trade.get("regime_confidence"),
        "option_symbol": trade.get("option_symbol"),
        "quantity": quantity,
        "opened_at": trade.get("opened_at"),
        "closed_at": trade.get("closed_at"),
        "held_minutes": held_minutes,
        "entry_underlying_price": trade.get("entry_underlying_price"),
        "exit_underlying_price": trade.get("exit_underlying_price"),
        "entry_option_price": entry,
        "exit_option_price": exit_price,
        "initial_stop_option_price": trade.get("initial_stop_option_price"),
        "final_stop_option_price": trade.get("current_stop_option_price"),
        "realized_pnl": realized,
        "max_risk_dollars": max_risk,
        "realized_r_multiple": round(realized / max_risk, 4) if realized is not None and max_risk > 0 else None,
        "mfe_dollars": mfe,
        "mae_dollars": mae,
        "mfe_r": round(mfe / max_risk, 4) if max_risk > 0 else None,
        "mae_r": round(mae / max_risk, 4) if max_risk > 0 else None,
        "profit_giveback_dollars": giveback,
        "profit_capture_percent": round(100.0 * realized / mfe, 2) if realized is not None and mfe > 0 else None,
        "exit_reason": trade.get("exit_reason"),
        "defense_level": trade.get("defense_level"),
        "defense_score": trade.get("defense_score"),
        "structure_kind": trade.get("structure_kind"),
        "structure_reference_price": trade.get("structure_reference_price"),
        "structure_exit_price": trade.get("structure_exit_price"),
        "entry_opportunity_id": None if entry_snapshot is None else entry_snapshot.get("id"),
        "entry_grade": None if entry_snapshot is None else entry_snapshot.get("grade"),
        "entry_confidence": None if entry_snapshot is None else entry_snapshot.get("confidence"),
        "call_score": None if entry_snapshot is None else entry_snapshot.get("call_alignment"),
        "put_score": None if entry_snapshot is None else entry_snapshot.get("put_alignment"),
        "higher_timeframe_score": components.get("higher_timeframe") if isinstance(components, dict) else None,
        "session_score": components.get("session") if isinstance(components, dict) else None,
        "trend_score": components.get("trend") if isinstance(components, dict) else None,
        "execution_score": components.get("execution") if isinstance(components, dict) else None,
        "location_score": components.get("location") if isinstance(components, dict) else None,
        "gex_context_score": components.get("gex_context") if isinstance(components, dict) else None,
        "contract_bid_at_entry": selected_candidate.get("bid"),
        "contract_ask_at_entry": selected_candidate.get("ask"),
        "contract_delta_at_entry": selected_candidate.get("delta"),
        "contract_volume_at_entry": selected_candidate.get("total_volume") or selected_candidate.get("volume"),
        "contract_open_interest_at_entry": selected_candidate.get("open_interest"),
        "contract_quote_timestamp": selected_candidate.get("quote_timestamp"),
        "app_version": None if entry_snapshot is None else entry_snapshot.get("app_version"),
        "active_profile": None if entry_snapshot is None else entry_snapshot.get("active_profile"),
        "config_hash": None if entry_snapshot is None else entry_snapshot.get("config_hash"),
        "entry_reason": trade.get("entry_reason"),
        "metadata_json": json.dumps(metadata, sort_keys=True, default=str),
        "mark_count": len(marks),
    }


def _timeline_row(trade: dict[str, Any], mark: dict[str, Any]) -> dict[str, Any]:
    quantity = int(trade.get("quantity") or 0)
    entry = _float(trade.get("entry_option_price"))
    bid = _float(mark.get("option_bid"), none_if_missing=True)
    initial_stop = _float(trade.get("initial_stop_option_price"))
    risk_per_contract = max(0.01, entry - initial_stop)
    pnl = None if bid is None else round((bid - entry) * 100.0 * quantity - _float(trade.get("entry_fee")), 2)
    r_multiple = None if bid is None else round((bid - entry) / risk_per_contract, 4)
    payload = _json_load(mark.get("payload_json"), {})
    row = dict(mark)
    row.update({
        "trade_id": int(trade["id"]),
        "trade_side": trade.get("side"),
        "trade_setup": trade.get("setup_name"),
        "entry_option_price": entry,
        "current_pnl_dollars": pnl,
        "current_r_multiple": r_multiple,
        "defense_score": payload.get("defense_score") if isinstance(payload, dict) else None,
        "defense_level": payload.get("defense_level") if isinstance(payload, dict) else None,
        "rsi_1m": payload.get("rsi_1m") if isinstance(payload, dict) else None,
        "rsi_2m": payload.get("rsi_2m") if isinstance(payload, dict) else None,
        "rsi_5m": payload.get("rsi_5m") if isinstance(payload, dict) else None,
        "exit_reason": payload.get("exit_reason") if isinstance(payload, dict) else None,
    })
    return row


def _post_exit_analysis(
    trade: dict[str, Any],
    window: list[dict[str, Any]],
    option_quotes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    closed = _parse_datetime(trade.get("closed_at"))
    exit_underlying = _float(trade.get("exit_underlying_price"), none_if_missing=True)
    side = str(trade.get("side") or "")
    output: dict[str, Any] = {
        "trade_id": int(trade["id"]),
        "side": side,
        "closed_at": trade.get("closed_at"),
        "exit_underlying_price": exit_underlying,
    }
    if closed is None or exit_underlying is None or exit_underlying <= 0:
        for horizon in (5, 10, 15):
            output[f"post_exit_return_{horizon}m_percent"] = None
            output[f"post_exit_directional_mfe_{horizon}m_percent"] = None
            output[f"post_exit_directional_mae_{horizon}m_percent"] = None
        return output
    direction = 1.0 if side == "CALL" else -1.0
    parsed = [(_parse_datetime(row.get("observed_at")), _float(row.get("qqq_price"), none_if_missing=True)) for row in window]
    parsed = [(stamp, price) for stamp, price in parsed if stamp is not None and price is not None and stamp > closed]
    for horizon in (5, 10, 15):
        values = [(stamp, price) for stamp, price in parsed if stamp <= closed + timedelta(minutes=horizon)]
        if not values:
            output[f"post_exit_return_{horizon}m_percent"] = None
            output[f"post_exit_directional_mfe_{horizon}m_percent"] = None
            output[f"post_exit_directional_mae_{horizon}m_percent"] = None
            continue
        directional = [direction * 100.0 * (price / exit_underlying - 1.0) for _, price in values]
        endpoint = directional[-1]
        output[f"post_exit_return_{horizon}m_percent"] = round(endpoint, 4)
        output[f"post_exit_directional_mfe_{horizon}m_percent"] = round(max(0.0, max(directional)), 4)
        output[f"post_exit_directional_mae_{horizon}m_percent"] = round(min(0.0, min(directional)), 4)

    quote_map = {int(row.get("horizon_minutes") or 0): row for row in (option_quotes or [])}
    entry_price = _float(trade.get("entry_option_price"), none_if_missing=True)
    quantity = int(trade.get("quantity") or 0)
    entry_fee = _float(trade.get("entry_fee"))
    exit_fee = _float(trade.get("exit_fee"))
    max_risk = _float(trade.get("max_risk_dollars"), none_if_missing=True)
    actual_pnl = _float(trade.get("realized_pnl"), none_if_missing=True)
    for horizon in (5, 10, 15):
        quote_row = quote_map.get(horizon)
        bid = None if quote_row is None else _float(quote_row.get("option_bid"), none_if_missing=True)
        ask = None if quote_row is None else _float(quote_row.get("option_ask"), none_if_missing=True)
        output[f"option_bid_{horizon}m"] = bid
        output[f"option_ask_{horizon}m"] = ask
        output[f"option_quote_captured_at_{horizon}m"] = None if quote_row is None else quote_row.get("captured_at")
        output[f"option_quote_timing_error_seconds_{horizon}m"] = None if quote_row is None else quote_row.get("elapsed_seconds")
        output[f"qqq_price_at_option_quote_{horizon}m"] = None if quote_row is None else quote_row.get("qqq_price")
        if bid is None or entry_price is None or quantity <= 0:
            output[f"hypothetical_pnl_{horizon}m"] = None
            output[f"hypothetical_r_{horizon}m"] = None
            output[f"pnl_difference_vs_actual_{horizon}m"] = None
            continue
        hypothetical = round((bid - entry_price) * 100.0 * quantity - entry_fee - exit_fee, 2)
        output[f"hypothetical_pnl_{horizon}m"] = hypothetical
        output[f"hypothetical_r_{horizon}m"] = None if not max_risk else round(hypothetical / max_risk, 4)
        output[f"pnl_difference_vs_actual_{horizon}m"] = None if actual_pnl is None else round(hypothetical - actual_pnl, 2)
    return output


def _select_entry_snapshot(trade: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    trade_id = int(trade["id"])
    opened = _parse_datetime(trade.get("opened_at"))
    candidates = [row for row in rows if row.get("open_trade_id") is not None and int(row["open_trade_id"]) == trade_id]
    entered = [row for row in candidates if str(row.get("decision_state")) == "ENTERED" or str(row.get("paper_action")) == "ENTERED"]
    candidates = entered or candidates
    if not candidates or opened is None:
        return None
    return min(candidates, key=lambda row: abs((_parse_datetime(row.get("observed_at")) or opened) - opened))


def _system_health_rows(data: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    previous_signature: tuple[Any, ...] | None = None
    for row in data["market_snapshots"]:
        ready = bool(int(row.get("ready_for_analysis") or 0))
        failed_text = str(row.get("failed_checks") or "")
        signature = (ready, failed_text, row.get("market_session"))
        if signature == previous_signature and ready:
            continue
        previous_signature = signature
        output.append({
            "collected_at": row.get("collected_at"),
            "market_session": row.get("market_session"),
            "ready_for_analysis": row.get("ready_for_analysis"),
            "qqq_price": row.get("qqq_price"),
            "vix_price": row.get("vix_price"),
            "option_contract_count": row.get("option_contract_count"),
            "failed_checks": failed_text,
            "sampling_reason": row.get("sampling_reason"),
        })
    return output


def _load_trade_decision_windows(connection: Any, managed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    windows = _trade_windows(managed)
    if not windows:
        return []
    earliest = min(start for start, _ in windows)
    latest = max(end for _, end in windows)
    columns = ", ".join(OPPORTUNITY_COMPACT_COLUMNS)
    rows = connection.execute(
        f"SELECT {columns} FROM opportunity_records WHERE observed_at>=? AND observed_at<=? ORDER BY observed_at, id",
        (earliest.isoformat(), latest.isoformat()),
    ).fetchall()
    selected = []
    for row in rows:
        stamp = _parse_datetime(row.get("observed_at"))
        if stamp is not None and any(start <= stamp <= end for start, end in windows):
            selected.append(row)
    return _reduce_trade_window_rows(selected, managed)


def _load_entry_context_rows(connection: Any, managed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected_ids: list[int] = []
    compact_columns = ", ".join(OPPORTUNITY_COMPACT_COLUMNS)
    for trade in managed:
        trade_id = int(trade["id"])
        opened = str(trade.get("opened_at") or "")
        rows = connection.execute(
            f"""SELECT {compact_columns} FROM opportunity_records
            WHERE open_trade_id=? AND (decision_state='ENTERED' OR paper_action='ENTERED')
            ORDER BY observed_at, id""",
            (trade_id,),
        ).fetchall()
        if not rows:
            rows = connection.execute(
                f"""SELECT {compact_columns} FROM opportunity_records
                WHERE open_trade_id=? ORDER BY ABS(julianday(observed_at)-julianday(?)), id LIMIT 1""",
                (trade_id, opened),
            ).fetchall()
        if rows:
            opened_dt = _parse_datetime(opened)
            best = min(
                rows,
                key=lambda row: abs((_parse_datetime(row.get("observed_at")) or opened_dt or datetime.min.replace(tzinfo=timezone.utc)) - (opened_dt or datetime.min.replace(tzinfo=timezone.utc))),
            )
            selected_ids.append(int(best["id"]))
    if not selected_ids:
        return []
    placeholders = ",".join("?" for _ in selected_ids)
    columns = ", ".join(ENTRY_CONTEXT_COLUMNS)
    return connection.execute(
        f"SELECT {columns} FROM opportunity_records WHERE id IN ({placeholders}) ORDER BY observed_at, id",
        tuple(selected_ids),
    ).fetchall()


def _load_configurations(connection: Any, start_text: str, end_text: str) -> dict[str, Any]:
    rows = connection.execute(
        """SELECT config_hash, MIN(config_json) AS config_json FROM opportunity_records
        WHERE trading_date_et BETWEEN ? AND ? AND config_hash IS NOT NULL AND config_hash<>''
        GROUP BY config_hash ORDER BY config_hash""",
        (start_text, end_text),
    ).fetchall()
    return {str(row["config_hash"]): _json_load(row.get("config_json"), {}) for row in rows}


def _reduce_trade_window_rows(rows: list[dict[str, Any]], managed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    windows_by_trade = _individual_trade_windows(managed)
    kept: list[dict[str, Any]] = []
    last_stamp: datetime | None = None
    last_signature: tuple[Any, ...] | None = None
    for row in sorted(rows, key=lambda item: (str(item.get("observed_at") or ""), int(item.get("id") or 0))):
        stamp = _parse_datetime(row.get("observed_at"))
        if stamp is None:
            continue
        related = [str(trade_id) for trade_id, start, end in windows_by_trade if start <= stamp <= end]
        if not related:
            continue
        signature = _opportunity_signature(row)
        important = _important_opportunity(row)
        periodic = last_stamp is None or (stamp - last_stamp).total_seconds() >= TRADE_WINDOW_SAMPLE_SECONDS
        if important or signature != last_signature or periodic:
            exported = _compact_opportunity_export(row)
            exported["related_trade_ids"] = "|".join(related)
            exported["sampling_reason"] = "event" if important or signature != last_signature else "10_second_sample"
            kept.append(exported)
            last_stamp = stamp
            last_signature = signature
    last_row = rows[-1]
    if kept and int(kept[-1].get("id") or 0) != int(last_row.get("id") or 0):
        stamp = _parse_datetime(last_row.get("observed_at"))
        if stamp is not None:
            related = [str(trade_id) for trade_id, start, end in windows_by_trade if start <= stamp <= end]
            if related:
                exported = _compact_opportunity_export(last_row)
                exported["related_trade_ids"] = "|".join(related)
                exported["sampling_reason"] = "window_end"
                kept.append(exported)
    return kept


def _reduce_opportunity_rows(rows: list[dict[str, Any]], interval_seconds: int) -> list[dict[str, Any]]:
    state: dict[tuple[Any, ...], tuple[datetime, tuple[Any, ...], int]] = {}
    kept: list[dict[str, Any]] = []
    latest_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in sorted(rows, key=lambda item: (str(item.get("observed_at") or ""), int(item.get("id") or 0))):
        stamp = _parse_datetime(row.get("observed_at"))
        if stamp is None:
            continue
        key = (
            row.get("trading_date_et"), row.get("opportunity_side"),
            row.get("best_setup") or row.get("selected_setup"),
            row.get("opportunity_class"), row.get("open_trade_id"), row.get("config_hash"),
        )
        signature = _opportunity_signature(row)
        previous = state.get(key)
        important = _important_opportunity(row)
        should_keep = previous is None or important or signature != previous[1] or (stamp - previous[0]).total_seconds() >= interval_seconds
        if should_keep:
            exported = _compact_opportunity_export(row)
            exported["sampling_reason"] = "event" if important or previous is None or signature != (previous[1] if previous else None) else "60_second_episode_sample"
            kept.append(exported)
            state[key] = (stamp, signature, int(row.get("id") or 0))
        latest_by_key[key] = row
    kept_ids = {int(row.get("id") or 0) for row in kept}
    for row in latest_by_key.values():
        row_id = int(row.get("id") or 0)
        if row_id in kept_ids:
            continue
        exported = _compact_opportunity_export(row)
        exported["sampling_reason"] = "episode_end"
        kept.append(exported)
    kept.sort(key=lambda item: (str(item.get("observed_at") or ""), int(item.get("id") or 0)))
    return kept


def _compact_opportunity_export(row: dict[str, Any]) -> dict[str, Any]:
    output = {key: row.get(key) for key in OPPORTUNITY_COMPACT_COLUMNS if key in row}
    output["paper_message"] = _truncate_text(output.get("paper_message"), 500)
    for key in ("reasons_json", "blockers_json", "hard_failures_json", "setup_assessments_json", "shadow_trade_ids_json"):
        if key in output:
            output[key] = _compact_json_text(output.get(key))
    return output


def _opportunity_signature(row: dict[str, Any]) -> tuple[Any, ...]:
    # Deliberately ignore continuously changing scores/reasons here. Those values are
    # retained in the timed samples; only true state/blocker/contract changes force an
    # extra row between samples.
    return tuple(row.get(key) for key in (
        "decision_state", "opportunity_side", "action", "grade", "selected_contract",
        "selected_setup", "best_setup", "best_setup_state", "regime_name",
        "paper_action", "opportunity_class", "shadow_action", "reentry_attempt",
    )) + (
        _normalized_json_signature(row.get("blockers_json")),
        _normalized_json_signature(row.get("hard_failures_json")),
    )


def _important_opportunity(row: dict[str, Any]) -> bool:
    return (
        str(row.get("decision_state") or "") in {"ENTERED", "EXITED"}
        or str(row.get("paper_action") or "") in {"ENTERED", "EXITED"}
        or str(row.get("opportunity_class") or "") in {"MANAGED_ENTRY", "SHADOW_ENTRY", "REENTRY_ATTEMPT"}
        or int(row.get("reentry_attempt") or 0) == 1
    )


def _individual_trade_windows(managed: list[dict[str, Any]]) -> list[tuple[int, datetime, datetime]]:
    output = []
    for trade in managed:
        opened = _parse_datetime(trade.get("opened_at"))
        if opened is None:
            continue
        closed = _parse_datetime(trade.get("closed_at")) or opened
        output.append((int(trade["id"]), opened - timedelta(minutes=20), closed + timedelta(minutes=15)))
    return output


def _reduce_trade_marks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[int(row.get("trade_id") or 0)].append(row)
    output: list[dict[str, Any]] = []
    for trade_rows in grouped.values():
        last_stamp: datetime | None = None
        last_signature: tuple[Any, ...] | None = None
        kept_ids: set[int] = set()
        ordered = sorted(trade_rows, key=lambda item: (str(item.get("marked_at") or ""), int(item.get("id") or 0)))
        for row in ordered:
            stamp = _parse_datetime(row.get("marked_at"))
            payload = _json_load(row.get("payload_json"), {})
            signature = (
                row.get("phase"), row.get("premium_stop_price"),
                payload.get("defense_level") if isinstance(payload, dict) else None,
                payload.get("exit_reason") if isinstance(payload, dict) else None,
            )
            periodic = stamp is not None and (last_stamp is None or (stamp - last_stamp).total_seconds() >= 5)
            if last_signature != signature or periodic or not output:
                compact = dict(row)
                compact["payload_json"] = _compact_trade_mark_payload(payload)
                output.append(compact)
                kept_ids.add(int(row.get("id") or 0))
                last_stamp = stamp or last_stamp
                last_signature = signature
        if ordered and int(ordered[-1].get("id") or 0) not in kept_ids:
            compact = dict(ordered[-1])
            compact["payload_json"] = _compact_trade_mark_payload(_json_load(ordered[-1].get("payload_json"), {}))
            output.append(compact)
    output.sort(key=lambda item: (str(item.get("marked_at") or ""), int(item.get("id") or 0)))
    return output


def _compact_trade_mark_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    allowed = (
        "defense_score", "defense_level", "defense_action", "defense_signals",
        "rsi_1m", "rsi_2m", "rsi_5m", "exit_reason", "profit_lock_stage",
        "current_r", "mfe_r", "mae_r", "data_defense", "structure_intact",
    )
    return {key: payload.get(key) for key in allowed if key in payload}


def _reduce_event_rows(rows: list[dict[str, Any]], timestamp_key: str, link_key: str) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    last_by_key: dict[tuple[Any, ...], datetime] = {}
    for row in sorted(rows, key=lambda item: (str(item.get(timestamp_key) or ""), int(item.get("id") or 0))):
        stamp = _parse_datetime(row.get(timestamp_key))
        signature = (row.get(link_key), row.get("event_type"), row.get("message"), _compact_json_text(row.get("payload_json")))
        previous = last_by_key.get(signature)
        if previous is not None and stamp is not None and (stamp - previous).total_seconds() < 60:
            continue
        compact = dict(row)
        if "payload_json" in compact:
            compact["payload_json"] = _compact_json_text(compact.get("payload_json"))
        output.append(compact)
        if stamp is not None:
            last_by_key[signature] = stamp
    return output


def _reduce_agent_decisions(rows: list[dict[str, Any]], windows: list[tuple[datetime, datetime]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    last_stamp: datetime | None = None
    last_signature: tuple[Any, ...] | None = None
    for row in rows:
        stamp = _parse_datetime(row.get("created_at"))
        if stamp is None:
            continue
        in_window = any(start <= stamp <= end for start, end in windows)
        interval = 10 if in_window else 60
        signature = tuple(row.get(key) for key in (
            "action", "bias", "grade", "hard_rules_passed", "selected_contract",
            "regime_name", "primary_trend", "market_phase",
        )) + (
            _normalized_json_signature(row.get("hard_failures_json")),
            _normalized_json_signature(row.get("blockers_json")),
        )
        if last_signature != signature or last_stamp is None or (stamp - last_stamp).total_seconds() >= interval:
            compact = dict(row)
            for key in ("reasons_json", "blockers_json", "call_checks_json", "put_checks_json", "hard_failures_json", "brain_state_json"):
                if key in compact:
                    compact[key] = _compact_json_text(compact.get(key))
            compact["sampling_reason"] = "state_change" if last_signature != signature else ("trade_window_10s" if in_window else "background_60s")
            output.append(compact)
            last_stamp = stamp
            last_signature = signature
    return output


def _reduce_generic_time_series(
    rows: list[dict[str, Any]], timestamp_key: str, signature_keys: tuple[str, ...], interval_seconds: int
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    last_stamp: datetime | None = None
    last_signature: tuple[Any, ...] | None = None
    for row in rows:
        stamp = _parse_datetime(row.get(timestamp_key))
        signature = tuple(row.get(key) for key in signature_keys)
        if last_signature != signature or last_stamp is None or (stamp is not None and (stamp - last_stamp).total_seconds() >= interval_seconds):
            compact = dict(row)
            for key, value in list(compact.items()):
                if key.endswith("_json"):
                    compact[key] = _compact_json_text(value)
            output.append(compact)
            last_signature = signature
            last_stamp = stamp or last_stamp
    return output


def _load_market_snapshot_samples(
    connection: Any, utc_start: datetime, utc_end: datetime, windows: list[tuple[datetime, datetime]]
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """SELECT id, collected_at, market_session, ready_for_analysis, qqq_price,
        qqq_vwap_1m, qqq_ema9_1m, qqq_ema20_1m, vix_price, option_contract_count
        FROM market_snapshots WHERE collected_at>=? AND collected_at<? ORDER BY collected_at, id""",
        (utc_start.isoformat(), utc_end.isoformat()),
    ).fetchall()
    selected: list[dict[str, Any]] = []
    last_stamp: datetime | None = None
    previous_health: tuple[Any, ...] | None = None
    detail_ids: list[int] = []
    for row in rows:
        stamp = _parse_datetime(row.get("collected_at"))
        if stamp is None:
            continue
        in_window = any(start <= stamp <= end for start, end in windows)
        interval = MARKET_TRADE_SAMPLE_SECONDS if in_window else MARKET_BACKGROUND_SAMPLE_SECONDS
        health = (int(row.get("ready_for_analysis") or 0), row.get("market_session"))
        transition = health != previous_health
        periodic = last_stamp is None or (stamp - last_stamp).total_seconds() >= interval
        if transition or periodic:
            compact = dict(row)
            compact["in_trade_window"] = int(in_window)
            compact["sampling_reason"] = "health_transition" if transition else ("trade_window_10s" if in_window else "background_60s")
            compact["failed_checks"] = ""
            selected.append(compact)
            last_stamp = stamp
            if transition and not bool(int(row.get("ready_for_analysis") or 0)):
                detail_ids.append(int(row["id"]))
        previous_health = health
    if rows and (not selected or int(selected[-1].get("id") or 0) != int(rows[-1].get("id") or 0)):
        compact = dict(rows[-1])
        stamp = _parse_datetime(compact.get("collected_at"))
        compact["in_trade_window"] = int(stamp is not None and any(start <= stamp <= end for start, end in windows))
        compact["sampling_reason"] = "range_end"
        compact["failed_checks"] = ""
        selected.append(compact)

    details: dict[int, str] = {}
    if detail_ids:
        placeholders = ",".join("?" for _ in detail_ids)
        payload_rows = connection.execute(
            f"SELECT id, snapshot_json FROM market_snapshots WHERE id IN ({placeholders})",
            tuple(detail_ids),
        ).fetchall()
        for item in payload_rows:
            payload = _json_load(item.get("snapshot_json"), {})
            checks = payload.get("checks", []) if isinstance(payload, dict) else []
            failed = [
                str(check.get("name") or "unknown")
                for check in checks if isinstance(check, dict) and not bool(check.get("passed"))
            ]
            details[int(item["id"])] = " | ".join(failed) or "Data gate not ready"
    for row in selected:
        if not bool(int(row.get("ready_for_analysis") or 0)):
            row["failed_checks"] = details.get(int(row.get("id") or 0), "Data gate remained not ready")
    return selected


def _normalized_json_signature(value: Any) -> str:
    parsed = _json_load(value, [])
    if isinstance(parsed, dict):
        items = [f"{key}:{parsed[key]}" for key in sorted(parsed)]
    elif isinstance(parsed, (list, tuple)):
        items = [str(item) for item in parsed]
    else:
        items = [str(parsed)]
    normalized = []
    for item in items:
        output = []
        in_number = False
        for character in item.lower():
            numeric = character.isdigit() or character in ".-$%"
            if numeric:
                if not in_number:
                    output.append("#")
                in_number = True
            else:
                output.append(character)
                in_number = False
        normalized.append("".join(output).strip())
    return "|".join(normalized)


def _compact_json_text(value: Any) -> str:
    parsed = _json_load(value, None)
    if parsed is None:
        return "" if value in (None, "") else _truncate_text(value, 4000)
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"), default=str)


def _truncate_text(value: Any, limit: int) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _trade_windows(managed: list[dict[str, Any]]) -> list[tuple[datetime, datetime]]:
    windows = []
    for trade in managed:
        opened = _parse_datetime(trade.get("opened_at"))
        if opened is None:
            continue
        closed = _parse_datetime(trade.get("closed_at")) or opened
        windows.append((opened - timedelta(minutes=20), closed + timedelta(minutes=15)))
    return _merge_windows(windows)


def _merge_windows(windows: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    if not windows:
        return []
    ordered = sorted(windows, key=lambda item: item[0])
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def _trade_report_html(
    trade: dict[str, Any],
    summary: dict[str, Any],
    entry_snapshot: dict[str, Any] | None,
    marks: list[dict[str, Any]],
    events: list[dict[str, Any]],
    window: list[dict[str, Any]],
    post: dict[str, Any],
) -> str:
    qqq_points = []
    for row in window:
        stamp = _parse_datetime(row.get("observed_at"))
        price = _float(row.get("qqq_price"), none_if_missing=True)
        if stamp is not None and price is not None:
            qqq_points.append((stamp, price))
    option_points = []
    for row in marks:
        stamp = _parse_datetime(row.get("marked_at"))
        bid = _float(row.get("option_bid"), none_if_missing=True)
        if stamp is not None and bid is not None:
            option_points.append((stamp, bid))
    entry_json = json.dumps(_compact_entry_evidence(entry_snapshot), indent=2, default=str)
    rows = "".join(
        f"<tr><td>{html.escape(str(key))}</td><td>{html.escape(_display(value, key))}</td></tr>"
        for key, value in summary.items()
        if key not in {"metadata_json", "entry_reason"}
    )
    event_rows = "".join(
        f"<tr><td>{html.escape(human_datetime(row.get('created_at'), include_seconds=True))}</td><td>{html.escape(str(row.get('event_type') or ''))}</td><td>{html.escape(str(row.get('message') or ''))}</td></tr>"
        for row in events
    ) or "<tr><td colspan='3'>No events recorded.</td></tr>"
    post_rows = "".join(
        f"<tr><td>{html.escape(str(key))}</td><td>{html.escape(_display(value, key))}</td></tr>"
        for key, value in post.items()
    )
    return f"""<!doctype html>
<html><head><meta charset='utf-8'><title>LMC Trade {int(trade['id'])} Review</title>
<style>{_report_css()}</style></head><body>
<header><div><div class='eyebrow'>LATINO MARKET CLUB · COMPLETE TRADE EVIDENCE</div><h1>Trade #{int(trade['id'])} · {html.escape(str(trade.get('side')))} · {html.escape(str(trade.get('setup_name')))}</h1></div><div class='pnl'>{html.escape(_money(summary.get('realized_pnl')))}</div></header>
<section class='grid'>
<div class='panel'><h2>QQQ decision window</h2>{_svg_chart(qqq_points, 'QQQ')}</div>
<div class='panel'><h2>Option bid / management</h2>{_svg_chart(option_points, 'Option bid')}</div>
</section>
<section class='grid'>
<div class='panel'><h2>Trade summary</h2><table>{rows}</table></div>
<div class='panel'><h2>Post-exit follow-through</h2><table>{post_rows}</table></div>
</section>
<section class='panel'><h2>Entry reason</h2><p>{html.escape(str(trade.get('entry_reason') or ''))}</p></section>
<section class='panel'><h2>Entry decision evidence</h2><pre>{html.escape(entry_json)}</pre></section>
<section class='panel'><h2>Trade event log</h2><table><tr><th>Time</th><th>Event</th><th>Message</th></tr>{event_rows}</table></section>
<footer>Generated by Latino Market Club Agent Trader. This is simulated-trading research evidence, not a broker statement.</footer>
</body></html>"""


def _summary_html(
    start_date: date,
    end_date: date,
    data: dict[str, list[dict[str, Any]]],
    derived: dict[str, Any],
) -> str:
    summaries = derived["trade_summaries"]
    closed = [row for row in summaries if str(row.get("status")) == "CLOSED"]
    pnls = [_float(row.get("realized_pnl")) for row in closed]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    total = round(sum(pnls), 2)
    win_rate = 100.0 * len(wins) / len(pnls) if pnls else 0.0
    gross_loss = abs(sum(losses))
    profit_factor = None if gross_loss == 0 else sum(wins) / gross_loss
    expectancy = total / len(pnls) if pnls else 0.0
    by_setup = _rollup(summaries, "setup_name")
    by_regime = _rollup(summaries, "regime_name")
    by_side = _rollup(summaries, "side")
    raw_shadow_pnl = round(sum(_float(row.get("realized_pnl")) for row in data["shadow_trades"] if str(row.get("status")) == "CLOSED"), 2)
    compatible_selected = [row for row in derived.get("managed_compatible_shadow", []) if bool(row.get("managed_compatible_selected"))]
    compatible_shadow_pnl = round(sum(_float(row.get("realized_pnl")) for row in compatible_selected), 2)
    metric_cards = [
        ("Managed trades", len(summaries)),
        ("Closed", len(closed)),
        ("Win rate", format_percent(win_rate, digits=1)),
        ("Total P&L", _money(total)),
        ("Expectancy", _money(expectancy)),
        ("Profit factor", "—" if profit_factor is None else f"{profit_factor:.2f}"),
        ("Raw shadow", f"{len(data['shadow_trades'])} / {_money(raw_shadow_pnl)}"),
        ("Managed-compatible shadow", f"{len(compatible_selected)} / {_money(compatible_shadow_pnl)}"),
        ("Significant opportunities", len(data["significant_opportunities"])),
    ]
    cards = "".join(f"<div class='metric'><span>{html.escape(str(label))}</span><strong>{html.escape(str(value))}</strong></div>" for label, value in metric_cards)
    trade_rows = "".join(
        "<tr>" + "".join(f"<td>{html.escape(_display(row.get(key), key))}</td>" for key in ("trade_id", "side", "setup_name", "regime_name", "opened_at", "held_minutes", "realized_pnl", "realized_r_multiple", "mfe_dollars", "mae_dollars", "exit_reason")) + "</tr>"
        for row in summaries
    ) or "<tr><td colspan='11'>No managed trades in this range.</td></tr>"
    return f"""<!doctype html><html><head><meta charset='utf-8'><title>LMC Review {human_date(start_date)} to {human_date(end_date)}</title><style>{_report_css()}</style></head><body>
<header><div><div class='eyebrow'>Latino Market Club · Compact Analysis Package</div><h1>{human_date(start_date)} → {human_date(end_date)}</h1><p>Upload-ready managed, shadow, decision, management, exit and health evidence without duplicated raw blobs.</p></div></header>
<section class='metrics'>{cards}</section>
<section class='grid'><div class='panel'><h2>By setup</h2>{_rollup_table(by_setup, 'Setup')}</div><div class='panel'><h2>By regime</h2>{_rollup_table(by_regime, 'Regime')}</div></section>
<section class='panel'><h2>By side</h2>{_rollup_table(by_side, 'Side')}</section>
<section class='panel'><h2>Managed trade evidence index</h2><table><tr><th>ID</th><th>Side</th><th>Setup</th><th>Regime</th><th>Opened</th><th>Held min</th><th>P&L</th><th>R</th><th>MFE</th><th>MAE</th><th>Exit</th></tr>{trade_rows}</table></section>
<section class='panel'><h2>How to use this package</h2><p>Start with this summary, open individual files in <code>trade_reports/</code>, then use the numbered CSV files for deeper statistical analysis. The entry snapshot, decision window, timeline, events and post-exit rows share the managed trade ID.</p></section>
<footer>Generated by Latino Market Club Agent Trader. Simulated execution only.</footer></body></html>"""


def _rollup(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    groups: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if str(row.get("status")) != "CLOSED":
            continue
        groups[str(row.get(key) or "UNKNOWN")].append(_float(row.get("realized_pnl")))
    output = []
    for name, values in sorted(groups.items()):
        wins = [value for value in values if value > 0]
        losses = [value for value in values if value < 0]
        output.append({
            "name": name,
            "trades": len(values),
            "win_rate": round(100.0 * len(wins) / len(values), 1) if values else 0.0,
            "pnl": round(sum(values), 2),
            "expectancy": round(mean(values), 2) if values else 0.0,
            "average_winner": round(mean(wins), 2) if wins else 0.0,
            "average_loser": round(mean(losses), 2) if losses else 0.0,
        })
    return output


def _rollup_table(rows: list[dict[str, Any]], label: str) -> str:
    body = "".join(
        f"<tr><td>{html.escape(str(row['name']))}</td><td>{row['trades']}</td><td>{format_percent(row['win_rate'], digits=1)}</td><td>{_money(row['pnl'])}</td><td>{_money(row['expectancy'])}</td></tr>"
        for row in rows
    ) or "<tr><td colspan='5'>No completed trades.</td></tr>"
    return f"<table><tr><th>{html.escape(label)}</th><th>Trades</th><th>Win rate</th><th>P&L</th><th>Expectancy</th></tr>{body}</table>"


def _manifest(start_date: date, end_date: date, data: dict[str, list[dict[str, Any]]], derived: dict[str, Any]) -> dict[str, Any]:
    return {
        "package_schema": "LMC_COMPACT_ANALYSIS_V2",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "start_date_et": start_date.isoformat(),
        "end_date_et": end_date.isoformat(),
        "counts": {
            "managed_trades": len(data["managed_trades"]),
            "trade_marks": len(data["paper_marks"]),
            "trade_events": len(data["paper_events"]),
            "entry_snapshots": len(derived["entry_snapshots"]),
            "trade_decision_window_rows": len(data["trade_decision_windows"]),
            "post_exit_option_quote_rows": len(data.get("post_exit_quotes", [])),
            "shadow_trades": len(data["shadow_trades"]),
            "managed_compatible_shadow_rows": len(derived.get("managed_compatible_shadow", [])),
            "shadow_events": len(data["shadow_events"]),
            "significant_opportunities": len(data["significant_opportunities"]),
            "reentry_attempts": len(data["reentry_attempts"]),
            "system_health_changes": len(derived["system_health"]),
            "agent_decisions": len(data["agent_decisions"]),
            "market_snapshots": len(data["market_snapshots"]),
        },
        "notes": [
            "All dates selected in US Eastern time.",
            "Managed paper fills use the app's simulated ask-in/bid-out model.",
            "Decision windows are sampled every 10 seconds plus every meaningful state change.",
            "Rejected opportunities are retained as state-change episodes plus one-minute samples.",
            "Market snapshots are scalar-only: 10-second trade-window samples and one-minute background samples.",
            "Raw shadow remains unlimited research; 08b derives a managed-compatible counterfactual with anti-chase intentionally omitted.",
            "Large repeated snapshot_json and config_json blobs remain safely in the local SQLite database and are not exported.",
        ],
    }


def _load_json_file(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text())
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _readme_text(start_date: date, end_date: date) -> str:
    return f"""LATINO MARKET CLUB — COMPACT ANALYSIS PACKAGE
Range (Eastern Time): {human_date(start_date)} through {human_date(end_date)}

START HERE
1. Open summary.html.
2. Open trade_reports/trade_<ID>_review.html for a visual lifecycle of one trade.
3. Use 02_trade_evidence_summary.csv for one-row-per-trade statistics.
4. Join the detailed CSV files using trade_id.

EVIDENCE MAP
01_managed_trades.csv                 Final raw managed-trade records.
02_trade_evidence_summary.csv         Derived P&L, R, MFE, MAE, capture and entry evidence.
03_entry_snapshots.csv                Exact compact decision/market/option context at entry.
04_trade_decision_windows.csv         20 minutes pre-entry through 15 minutes post-exit; 10-second samples plus state changes.
05_trade_timeline.csv                 Option bid/ask, stop, P&L, R and defense while open.
06_trade_events.csv                   Entry, stop, defense, data and exit events.
07_post_exit_analysis.csv             5/10/15-minute QQQ follow-through plus held-option bid/ask and hypothetical P&L when captured.
08_shadow_trades.csv                   Unlimited raw unique shadow episodes.
08b_managed_compatible_shadow.csv       Counterfactual: one position + cooldown + daily risk/Green Day, anti-chase omitted.
09_shadow_events.csv                   Shadow lifecycle events.
10_qualified_and_rejected_opportunities.csv  Deduplicated opportunity episodes plus one-minute samples.
11_reentry_attempts.csv               Same-setup re-entry attempts blocked by reset logic.
12_system_health.csv                  Data readiness changes and failed checks.
13_agent_decisions.csv                Agent-level decisions in the selected range.
14_market_snapshots.csv               Scalar one-minute background, 10-second trade-window and health-transition context.
15_strategy_signals.csv               Recorded strategy signals.
16_risk_decisions.csv                 Recorded risk approvals/rejections.
configurations/                       Exact configuration hashes used plus current config files.
trade_reports/                        One self-contained HTML review per managed trade.

Large raw snapshot/config blobs remain in the local SQLite journal and are intentionally excluded from this upload-ready package.
This package contains simulated-trading research evidence. It is not a broker statement.
"""


def _compact_entry_evidence(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {"available": False}
    return {
        "available": True,
        "opportunity_id": row.get("id"),
        "observed_at": row.get("observed_at"),
        "action": row.get("action"),
        "grade": row.get("grade"),
        "confidence": row.get("confidence"),
        "call_alignment": row.get("call_alignment"),
        "put_alignment": row.get("put_alignment"),
        "selected_contract": row.get("selected_contract"),
        "selected_setup": row.get("selected_setup"),
        "regime_name": row.get("regime_name"),
        "regime_confidence": row.get("regime_confidence"),
        "reasons": _json_load(row.get("reasons_json"), []),
        "blockers": _json_load(row.get("blockers_json"), []),
        "hard_failures": _json_load(row.get("hard_failures_json"), []),
        "setup_assessments": _json_load(row.get("setup_assessments_json"), []),
        "indicators": _compact_indicators(_json_load(row.get("indicators_json"), {})),
        "market": _compact_market_context(_json_load(row.get("market_json"), {})),
        "gex": _compact_gex(_json_load(row.get("gex_json"), {})),
        "option": _compact_option_context(_json_load(row.get("option_json"), {})),
        "app_version": row.get("app_version"),
        "active_profile": row.get("active_profile"),
        "config_hash": row.get("config_hash"),
    }


def _entry_snapshot_export(row: dict[str, Any]) -> dict[str, Any]:
    exported = _compact_opportunity_export(row)
    exported["indicator_context_json"] = _compact_indicators(_json_load(row.get("indicators_json"), {}))
    exported["market_context_json"] = _compact_market_context(_json_load(row.get("market_json"), {}))
    exported["gex_context_json"] = _compact_gex(_json_load(row.get("gex_json"), {}))
    exported["contract_context_json"] = _compact_option_context(_json_load(row.get("option_json"), {}))
    return exported


def _compact_indicators(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    allowed = (
        "symbol", "interval_minutes", "timestamp", "close", "vwap", "ema9", "ema20",
        "ema50", "ema200", "atr14", "relative_volume", "adx14", "rsi14",
        "ema9_slope", "ema20_slope", "close_change_percent", "last_high", "last_low",
        "bollinger_bandwidth_percentile", "squeeze_on", "squeeze_fired",
        "squeeze_momentum", "roc10", "price", "bid", "ask", "net_change_percent",
    )
    output: dict[str, Any] = {}
    for name, value in payload.items():
        if isinstance(value, dict):
            output[str(name)] = {key: value.get(key) for key in allowed if key in value}
        elif value is not None:
            output[str(name)] = value
    return output


def _compact_market_context(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    output: dict[str, Any] = {}
    for key in ("bullish_market_count", "bearish_market_count", "market_count", "ready_for_analysis"):
        if key in payload:
            output[key] = payload.get(key)
    checks = payload.get("checks")
    if isinstance(checks, list):
        output["checks"] = [
            {key: item.get(key) for key in ("name", "passed", "detail", "critical") if key in item}
            for item in checks if isinstance(item, dict)
        ]
    for key in ("structure_1m", "structure_2m", "structure_5m"):
        value = payload.get(key)
        if isinstance(value, dict):
            output[key] = {
                item: value.get(item)
                for item in (
                    "symbol", "interval_minutes", "as_of", "latest_completed_candle_at",
                    "latest_completed_close", "latest_higher_low", "latest_higher_low_at",
                    "latest_lower_high", "latest_lower_high_at", "confirmed_swing_lows",
                    "confirmed_swing_highs",
                ) if item in value
            }
    for key in ("market_structure_brain", "decision_components"):
        value = payload.get(key)
        if isinstance(value, dict):
            output[key] = value
    context = payload.get("context_v2")
    if isinstance(context, dict):
        compact_context = {
            key: context.get(key)
            for key in (
                "as_of", "overall_direction", "overall_score", "higher_timeframe_score",
                "session_score", "execution_score", "alignment_label", "trade_style",
                "compression_timeframes", "expansion_timeframes", "squeeze_fired_timeframes",
                "reasons",
            ) if key in context
        }
        timeframes = context.get("timeframes")
        if isinstance(timeframes, list):
            compact_context["timeframes"] = [
                {
                    key: item.get(key)
                    for key in (
                        "timeframe", "close", "trend", "structure", "score", "ema_alignment",
                        "rsi14", "adx14", "bollinger_bandwidth_percentile", "squeeze_state",
                        "momentum", "reasons",
                    ) if key in item
                }
                for item in timeframes if isinstance(item, dict)
            ]
        levels = context.get("levels")
        if isinstance(levels, dict):
            compact_context["levels"] = {
                key: levels.get(key)
                for key in (
                    "previous_day_high", "previous_day_low", "previous_close",
                    "previous_week_high", "previous_week_low", "premarket_high", "premarket_low",
                    "opening_range_15_high", "opening_range_15_low", "opening_range_30_high",
                    "opening_range_30_low", "session_volume_poc", "session_value_area_high",
                    "session_value_area_low", "nearest_support", "nearest_resistance",
                ) if key in levels
            }
        output["context_v2"] = compact_context
    return output


def _compact_gex(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    allowed = (
        "as_of", "underlying_price", "net_gex", "call_gex", "put_gex", "regime",
        "call_wall", "put_wall", "dominant_gamma_strike", "local_flip_strike",
        "modeled_zero_gamma", "gamma_slope", "call_wall_strength", "put_wall_strength",
        "magnet_strike", "dealer_pressure_score", "dealer_pressure_label",
        "confidence_score", "confidence_label", "gamma_coverage_percent",
        "iv_coverage_percent", "contracts_used", "expirations_used", "strike_span_low",
        "strike_span_high", "maximum_dte",
    )
    return {key: payload.get(key) for key in allowed if key in payload}


def _compact_option_context(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    output: dict[str, Any] = {}
    allowed = (
        "symbol", "put_call", "description", "expiration_date", "days_to_expiration",
        "strike", "delta", "bid", "ask", "mark", "volume", "open_interest",
        "spread", "spread_percent", "score", "reasons", "estimated_debit",
        "quote_timestamp", "score_components", "selection_profile",
    )
    for key in ("call_candidate", "put_candidate"):
        candidate = payload.get(key)
        if isinstance(candidate, dict):
            output[key] = {name: candidate.get(name) for name in allowed if name in candidate}
    if "option_contract_count" in payload:
        output["option_contract_count"] = payload.get("option_contract_count")
    return output


def _svg_chart(points: list[tuple[datetime, float]], label: str) -> str:
    if len(points) < 2:
        return "<div class='empty'>Not enough stored points for this chart.</div>"
    width, height, pad = 760, 240, 36
    values = [value for _, value in points]
    minimum, maximum = min(values), max(values)
    if math.isclose(minimum, maximum):
        minimum -= 0.5
        maximum += 0.5
    start, end = points[0][0], points[-1][0]
    span = max(1.0, (end - start).total_seconds())
    coords = []
    for stamp, value in points:
        x = pad + ((stamp - start).total_seconds() / span) * (width - pad * 2)
        y = pad + (maximum - value) / (maximum - minimum) * (height - pad * 2)
        coords.append(f"{x:.1f},{y:.1f}")
    return (
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-label='{html.escape(label)}'>"
        f"<rect width='{width}' height='{height}' rx='14' fill='#08121e'/><line x1='{pad}' y1='{height-pad}' x2='{width-pad}' y2='{height-pad}' stroke='#2b3a4e'/>"
        f"<polyline fill='none' stroke='#59b0ff' stroke-width='3' points='{' '.join(coords)}'/>"
        f"<text x='{pad}' y='22' fill='#8fa0b4' font-size='13'>{html.escape(label)} · {format_money(minimum)}–{format_money(maximum)}</text></svg>"
    )


def _report_css() -> str:
    return """
:root{--bg:#071019;--panel:#101b29;--border:#2b3a4e;--text:#eef4fb;--muted:#8fa0b4;--green:#36d96f;--red:#ff625b;--blue:#59b0ff;--gold:#e4b74c}
*{box-sizing:border-box}body{margin:0;padding:32px;background:linear-gradient(135deg,var(--bg),#0a1420);color:var(--text);font-family:Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}header{display:flex;justify-content:space-between;gap:24px;align-items:flex-start;margin-bottom:22px}h1{margin:6px 0;font-size:30px}h2{font-size:18px;margin:0 0 14px}.eyebrow{color:var(--blue);font-weight:800;font-size:12px;letter-spacing:.12em}.pnl{font-size:34px;font-weight:900}.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:16px}.metric,.panel{background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-radius:16px;padding:16px;box-shadow:0 12px 30px rgba(0,0,0,.25)}.metric span{display:block;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}.metric strong{display:block;font-size:25px;margin-top:8px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:14px}.panel{margin-bottom:14px;overflow:auto}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:9px;border-bottom:1px solid #253348;vertical-align:top}th{color:var(--muted)}pre{white-space:pre-wrap;word-break:break-word;background:#08121e;padding:14px;border-radius:12px;color:#c8d6e6;max-height:720px;overflow:auto}.empty{color:var(--muted);padding:50px 10px;text-align:center;background:#08121e;border-radius:14px}code{color:#7ec4ff}footer{color:var(--muted);font-size:12px;margin-top:26px}@media(max-width:850px){body{padding:16px}.metrics{grid-template-columns:repeat(2,1fr)}.grid{grid-template-columns:1fr}header{display:block}.pnl{margin-top:10px}}
"""


def _write_csv(archive: zipfile.ZipFile, path: str, rows: list[dict[str, Any]]) -> None:
    output = io.StringIO(newline="")
    if rows:
        fieldnames: list[str] = []
        seen: set[str] = set()
        for row in rows:
            for key in row.keys():
                if key not in seen:
                    seen.add(key)
                    fieldnames.append(str(key))
        writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(row.get(key)) for key in fieldnames})
    archive.writestr(path, output.getvalue().encode("utf-8-sig"))


def _write_json(archive: zipfile.ZipFile, path: str, payload: Any) -> None:
    archive.writestr(path, json.dumps(payload, indent=2, sort_keys=True, default=str).encode("utf-8"))


def _write_text(archive: zipfile.ZipFile, path: str, text: str) -> None:
    archive.writestr(path, text.encode("utf-8"))


def _rows_for_ids(connection: Any, table: str, column: str, ids: list[int], order_by: str) -> list[dict[str, Any]]:
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    return connection.execute(
        f"SELECT * FROM {table} WHERE {column} IN ({placeholders}) ORDER BY {order_by}",
        tuple(ids),
    ).fetchall()


def _utc_bounds(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(start_date, time.min, tzinfo=EASTERN).astimezone(timezone.utc)
    end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=EASTERN).astimezone(timezone.utc)
    return start, end


def _validate_range(start_date: date, end_date: date) -> None:
    if end_date < start_date:
        raise ValueError("End date must be on or after start date")
    if (end_date - start_date).days > 366:
        raise ValueError("Review range cannot exceed 367 calendar days")


def _timestamp_in_et_range(value: Any, start_date: date, end_date: date) -> bool:
    stamp = _parse_datetime(value)
    return stamp is not None and start_date <= as_eastern(stamp).date() <= end_date


def _timestamp_in_utc_range(value: Any, start: datetime, end: datetime) -> bool:
    stamp = _parse_datetime(value)
    return stamp is not None and start <= stamp < end


def _parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _float(value: Any, *, none_if_missing: bool = False) -> float | None:
    if value in (None, ""):
        return None if none_if_missing else 0.0
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None if none_if_missing else 0.0
    if not math.isfinite(parsed):
        return None if none_if_missing else 0.0
    return parsed


def _json_load(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if value in (None, ""):
        return default
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, sort_keys=True, default=str)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _dict_factory(cursor: Any, row: tuple[Any, ...]) -> dict[str, Any]:
    return {cursor.description[index][0]: row[index] for index in range(len(row))}


def _display(value: Any, key: str | None = None) -> str:
    return str(format_display_value(key or "value", value))


def _money(value: Any) -> str:
    return format_money(value, signed=True)


def _safe_name(value: str) -> str:
    return "".join(character if character.isalnum() or character in "-_" else "_" for character in value)[:80]
