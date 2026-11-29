from __future__ import annotations

import json
import os
import resource
import time
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import __version__
from ..market_clock import as_eastern
from ..settings import Settings
from ..storage.database import Database
from ..token_lifecycle import inspect_schwab_token


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return value


def read_realtime_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text())
    except Exception as exc:
        return {
            "version": __version__,
            "engine": {
                "status": "WAITING",
                "last_action": "WAITING",
                "last_paper_action": "NONE",
                "last_error": str(exc),
            },
            "equities": {},
            "options": {},
            "candles": {},
            "selected_contracts": {"call": None, "put": None},
            "selection_diagnostics": {"call": [], "put": []},
            "context": {"age_ms": None, "last_refresh_duration_ms": None},
            "health": {"ready": False, "blockers": ["Realtime state unavailable"]},
        }
    return raw if isinstance(raw, dict) else {}


def _position_payload(database: Database, state: dict[str, Any]) -> dict[str, Any] | None:
    trade = database.get_open_paper_trade()
    if trade is None:
        return None

    streamed = (state.get("options") or {}).get(trade.option_symbol) or {}
    live_bid = streamed.get("bid")
    current_bid = float(live_bid) if live_bid is not None else trade.current_option_price
    estimated_exit_fee = trade.entry_fee
    unrealized = round(
        (current_bid - trade.entry_option_price) * 100.0 * trade.quantity
        - trade.entry_fee
        - estimated_exit_fee,
        2,
    )
    risk = float(trade.max_risk_dollars or 0.0)
    r_multiple = round(unrealized / risk, 2) if risk > 0 else None
    opened_at = trade.opened_at
    if opened_at.tzinfo is None:
        opened_at = opened_at.replace(tzinfo=timezone.utc)
    seconds_open = max(0, int((datetime.now(timezone.utc) - opened_at.astimezone(timezone.utc)).total_seconds()))

    return {
        "id": trade.id,
        "status": trade.status,
        "side": trade.side,
        "option_symbol": trade.option_symbol,
        "option_description": trade.option_description,
        "strike": trade.strike,
        "expiration_date": trade.expiration_date,
        "days_to_expiration": trade.days_to_expiration,
        "quantity": trade.quantity,
        "opened_at": trade.opened_at.isoformat(),
        "entry_underlying_price": trade.entry_underlying_price,
        "entry_option_price": trade.entry_option_price,
        "current_option_bid": current_bid,
        "current_option_ask": streamed.get("ask", trade.last_option_ask),
        "initial_stop_option_price": trade.initial_stop_option_price,
        "current_stop_option_price": trade.current_stop_option_price,
        "target_option_price": trade.target_option_price,
        "highest_option_bid": trade.highest_option_bid,
        "lowest_option_bid": trade.lowest_option_bid,
        "unrealized_pnl": unrealized,
        "r_multiple": r_multiple,
        "seconds_open": seconds_open,
        "setup_name": trade.setup_name,
        "regime_name": trade.regime_name,
        "regime_confidence": trade.regime_confidence,
        "defense_score": trade.defense_score,
        "defense_level": trade.defense_level,
        "structure_kind": trade.structure_kind,
        "entry_reason": trade.entry_reason,
        "quote_age_ms": streamed.get("age_ms"),
    }


def _performance_payload(database: Database) -> dict[str, Any]:
    performance = _jsonable(database.paper_performance())
    now_et = as_eastern(datetime.now(timezone.utc))
    trading_date = now_et.date().isoformat()
    performance["today_pnl"] = round(database.paper_pnl_for_date(trading_date), 2)
    performance["trades_today"] = database.paper_trades_today(trading_date)
    performance["sessions"] = database.paper_session_count()
    return performance


def _iso_age_ms(value: Any) -> float | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return round(max(0.0, (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds() * 1000.0), 2)
    except Exception:
        return None


def _server_health(settings: Settings, state: dict[str, Any], started_monotonic: float) -> dict[str, Any]:
    state_path = settings.realtime_state_path
    state_age_seconds: float | None = None
    try:
        state_age_seconds = max(0.0, time.time() - state_path.stat().st_mtime)
    except OSError:
        pass

    db_size = 0
    try:
        db_size = settings.database_path.stat().st_size
    except OSError:
        pass

    load_average: list[float] | None
    try:
        load_average = [round(value, 2) for value in os.getloadavg()]
    except (AttributeError, OSError):
        load_average = None

    usage = resource.getrusage(resource.RUSAGE_SELF)
    max_rss = usage.ru_maxrss
    max_rss_mb = round(max_rss / (1024 * 1024), 1) if max_rss > 10_000_000 else round(max_rss / 1024, 1)
    uptime = max(0.001, time.monotonic() - started_monotonic)
    average_cpu_percent = round(100.0 * (float(usage.ru_utime) + float(usage.ru_stime)) / uptime, 1)

    engine = state.get("engine") or {}
    qqq = (state.get("equities") or {}).get("QQQ") or {}
    context = state.get("context") or {}
    candle_book = (state.get("candles") or {}).get("QQQ") or {}
    health = state.get("health") or {}
    auth = inspect_schwab_token(settings.schwab_token_path)
    return {
        "server_uptime_seconds": max(0, int(uptime)),
        "state_file_age_seconds": None if state_age_seconds is None else round(state_age_seconds, 2),
        "database_size_bytes": db_size,
        "process_max_rss_mb": max_rss_mb,
        "average_cpu_percent": average_cpu_percent,
        "load_average": load_average,
        "engine_status": engine.get("status", "UNKNOWN"),
        "engine_updated_at": engine.get("updated_at"),
        "engine_last_error": engine.get("last_error"),
        "decision_latency_ms": engine.get("last_decision_latency_ms"),
        "qqq_quote_age_ms": qqq.get("age_ms"),
        "stream_message_age_ms": _iso_age_ms(engine.get("last_stream_message_at")),
        "chart_update_age_ms": _iso_age_ms(candle_book.get("updated_at")),
        "context_age_ms": context.get("age_ms"),
        "rest_refresh_duration_ms": context.get("last_refresh_duration_ms"),
        "data_gate_ready": bool(health.get("ready")),
        "data_gate_blockers": list(health.get("blockers") or []),
        "schwab_auth": auth.as_dict(),
        "live_orders_locked": True,
        "simulated_only": True,
    }


def build_remote_payload(
    settings: Settings,
    database: Database,
    *,
    started_monotonic: float,
) -> dict[str, Any]:
    state = read_realtime_state(settings.realtime_state_path)
    remote_metadata: dict[str, Any] = {}
    remote_path = settings.realtime_state_path.parent / "remote_access.json"
    try:
        loaded = json.loads(remote_path.read_text())
        if isinstance(loaded, dict):
            remote_metadata = loaded
    except Exception:
        remote_metadata = {}

    return {
        "version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "state": state,
        "position": _position_payload(database, state),
        "performance": _performance_payload(database),
        "recent_trades": database.recent_paper_trades(20),
        "recent_events": database.recent_paper_events(30),
        "shadow_performance": database.shadow_performance(),
        "recent_shadow_trades": database.recent_shadow_trades(30),
        "shadow_open_count": len(database.open_shadow_trades()),
        "server_health": _server_health(settings, state, started_monotonic),
        "remote_access": remote_metadata,
    }
