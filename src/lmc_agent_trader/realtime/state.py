from __future__ import annotations

import json
import os
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RealtimeStateStore:
    """Thread-safe merged state for the Schwab Streamer and live cockpit.

    Schwab Change-delivery messages contain only fields that changed. This
    store intentionally merges partial updates instead of replacing the quote.
    It also writes an atomic JSON snapshot for the separate cockpit process.
    """

    def __init__(self, output_path: Path, *, version: str = "1.8.12.2"):
        self.output_path = Path(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._last_publish_monotonic = 0.0
        self._state: dict[str, Any] = {
            "version": version,
            "engine": {
                "status": "STARTING",
                "started_at": utc_now_iso(),
                "updated_at": utc_now_iso(),
                "connected_at": None,
                "last_stream_message_at": None,
                "last_decision_at": None,
                "last_decision_latency_ms": None,
                "last_action": "BOOTING",
                "last_paper_action": "NONE",
                "last_error": None,
                "reconnect_count": 0,
                "decision_count": 0,
            },
            "equities": {},
            "options": {},
            "candles": {},
            "selected_contracts": {"call": None, "put": None},
            "selection_diagnostics": {"call": [], "put": []},
            "context": {"last_full_refresh_at": None, "age_ms": None, "last_refresh_duration_ms": None},
            "health": {"ready": False, "blockers": ["Engine starting"]},
        }
        self.publish(force=True)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            state = deepcopy(self._state)
        now_ms = int(time.time() * 1000)
        for collection in ("equities", "options"):
            for item in state.get(collection, {}).values():
                # Transport freshness must be based on when this process actually
                # received a Change-delivery update. Schwab can omit unchanged
                # exchange timestamp fields, so reusing an older quote_time_ms
                # made healthy live traffic look stale and incorrectly activated
                # DATA DEFENSE. Keep exchange age separately for diagnostics.
                receipt_ts = item.get("receipt_time_ms")
                exchange_candidates = [
                    item.get("quote_time_ms"),
                    item.get("trade_time_ms"),
                    item.get("bid_time_ms"),
                    item.get("ask_time_ms"),
                ]
                exchange_values = [int(value) for value in exchange_candidates if value is not None]
                exchange_ts = max(exchange_values) if exchange_values else None
                item["age_ms"] = None if receipt_ts is None else max(0, now_ms - int(receipt_ts))
                item["exchange_age_ms"] = None if exchange_ts is None else max(0, now_ms - exchange_ts)
        context_at = state.get("context", {}).get("last_full_refresh_at_ms")
        if context_at:
            state["context"]["age_ms"] = max(0, now_ms - int(context_at))
        return state

    def update_engine(self, **values: Any) -> None:
        with self._lock:
            self._state["engine"].update(values)
            self._state["engine"]["updated_at"] = utc_now_iso()
        self.publish()

    def mark_stream_message(self) -> None:
        self.update_engine(last_stream_message_at=utc_now_iso())

    def merge_quote(self, asset: str, symbol: str, values: dict[str, Any]) -> None:
        collection = "options" if asset.upper() == "OPTION" else "equities"
        clean_symbol = str(symbol).strip()
        receipt_ms = int(time.time() * 1000)
        with self._lock:
            current = self._state[collection].setdefault(clean_symbol, {"symbol": clean_symbol})
            for key, value in values.items():
                if value is not None:
                    current[key] = value
            current["receipt_time_ms"] = receipt_ms
            current["updated_at"] = utc_now_iso()
            self._state["engine"]["last_stream_message_at"] = utc_now_iso()
            self._state["engine"]["updated_at"] = utc_now_iso()
        self.publish()

    def set_candles(self, symbol: str, candles: list[dict[str, Any]], *, sequence: int | None = None) -> None:
        with self._lock:
            self._state["candles"][symbol] = {
                "items": candles[-600:],
                "last_sequence": sequence,
                "updated_at": utc_now_iso(),
            }
        self.publish()

    def set_contracts(
        self,
        call_symbol: str | None,
        put_symbol: str | None,
        *,
        call_reasons: list[str] | tuple[str, ...] = (),
        put_reasons: list[str] | tuple[str, ...] = (),
    ) -> None:
        with self._lock:
            self._state["selected_contracts"] = {"call": call_symbol, "put": put_symbol}
            self._state["selection_diagnostics"] = {
                "call": list(call_reasons),
                "put": list(put_reasons),
            }
        self.publish()

    def set_context_refresh(self, timestamp_ms: int, *, duration_ms: float | None = None) -> None:
        with self._lock:
            self._state["context"]["last_full_refresh_at_ms"] = int(timestamp_ms)
            self._state["context"]["last_full_refresh_at"] = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).isoformat()
            if duration_ms is not None:
                self._state["context"]["last_refresh_duration_ms"] = round(float(duration_ms), 2)
        self.publish()

    def set_health(self, ready: bool, blockers: list[str]) -> None:
        with self._lock:
            self._state["health"] = {"ready": bool(ready), "blockers": list(blockers)}
        self.publish()

    def record_decision(self, *, action: str, paper_action: str, latency_ms: float) -> None:
        with self._lock:
            engine = self._state["engine"]
            engine["last_decision_at"] = utc_now_iso()
            engine["last_decision_latency_ms"] = round(float(latency_ms), 2)
            engine["last_action"] = action
            engine["last_paper_action"] = paper_action
            engine["decision_count"] = int(engine.get("decision_count", 0)) + 1
            engine["updated_at"] = utc_now_iso()
        self.publish(force=True)

    def publish(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_publish_monotonic < 0.10:
            return
        self._last_publish_monotonic = now
        data = self.snapshot()
        temp = self.output_path.with_suffix(self.output_path.suffix + ".tmp")
        temp.write_text(json.dumps(data, indent=2, default=str) + "\n")
        os.replace(temp, self.output_path)
