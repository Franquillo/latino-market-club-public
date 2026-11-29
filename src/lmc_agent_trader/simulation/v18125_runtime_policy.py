"""v1.8.12.5 managed-entry policy backport.

This module preserves the runtime behavior verified in the v1.8.12.5 research
journal while the repository catches up with the installed build. It is applied
from ``simulation.__init__`` after ``PaperTradingEngine`` is imported.
"""
from __future__ import annotations

import json
from datetime import datetime

from .paper_engine import PaperTradingEngine, _utc


_ORIGINAL_PROCESS = PaperTradingEngine.process
_ORIGINAL_ENTRY_BLOCKERS = PaperTradingEngine._entry_blockers
_ORIGINAL_SET_REENTRY_GUARD = PaperTradingEngine._set_reentry_guard
_ORIGINAL_OBSERVE_REENTRY_RESET = PaperTradingEngine._observe_reentry_reset


def _v18125_reset_enabled(self) -> bool:
    """Use the newer reset semantics only when that runtime config is explicit.

    This keeps legacy/synthetic callers backward compatible while the installed
    v1.8.12.5 config opts into the verified 3-minute / 0.35-ATR reset policy.
    """
    return (
        "same_direction_reentry_min_reset_minutes" in self.simulation_config
        or "same_direction_reentry_reset_atr" in self.simulation_config
    )


def _process_v18125(self, snapshot, decision, option_chain, *, kill_switch_active: bool, enabled: bool = True):
    self._v18125_current_snapshot = snapshot
    return _ORIGINAL_PROCESS(
        self,
        snapshot,
        decision,
        option_chain,
        kill_switch_active=kill_switch_active,
        enabled=enabled,
    )


def _entry_blockers_v18125(
    self,
    snapshot,
    candidate,
    side: str,
    kill_switch_active: bool,
    *,
    decision,
    selected_setup: str,
) -> list[str]:
    blockers = _ORIGINAL_ENTRY_BLOCKERS(
        self,
        snapshot,
        candidate,
        side,
        kill_switch_active,
        decision=decision,
        selected_setup=selected_setup,
    )
    raw = self.simulation_config.get("managed_setup_blocklist", [])
    blocked = {str(value).strip().upper() for value in raw if str(value).strip()}
    if str(selected_setup).upper() in blocked:
        message = (
            "Breakdown/Breakout Failed Retest triggered but is research-only for managed paper trading; "
            "Shadow continues collecting it while managed expectancy is revalidated."
            if str(selected_setup).upper() == "FAILED_RETEST_CONTINUATION"
            else f"{selected_setup} is quarantined from managed paper trading while Shadow continues research collection."
        )
        self.database.record_paper_event(
            _utc(snapshot.collected_at),
            "MANAGED_SETUP_QUARANTINE",
            None,
            message,
            payload={"setup_name": selected_setup, "managed_setup_blocklist": sorted(blocked)},
        )
        blockers.append(f"Managed setup quarantine: {selected_setup}")
    return blockers


def _set_reentry_guard_v18125(self, trade) -> None:
    _ORIGINAL_SET_REENTRY_GUARD(self, trade)
    if not self._reentry_guard_enabled() or not _v18125_reset_enabled(self):
        return
    guard = self._load_reentry_guard()
    if not guard:
        return
    guard.update(
        {
            "exit_underlying_price": getattr(trade, "exit_underlying_price", None),
            "structure_reference_price": getattr(trade, "structure_reference_price", None),
            "structure_confirmed_at": (
                None
                if getattr(trade, "structure_confirmed_at", None) is None
                else _utc(trade.structure_confirmed_at).isoformat()
            ),
        }
    )
    self.database.set_state("paper_reentry_guard", json.dumps(guard))


def _observe_reentry_reset_v18125(self, side: str | None, setup_name: str | None, now) -> None:
    if not self._reentry_guard_enabled():
        return
    if not _v18125_reset_enabled(self):
        _ORIGINAL_OBSERVE_REENTRY_RESET(self, side, setup_name, now)
        return

    guard = self._load_reentry_guard()
    if not guard or bool(guard.get("reset_observed")):
        return

    snapshot = getattr(self, "_v18125_current_snapshot", None)
    if snapshot is None:
        return

    closed_raw = guard.get("closed_at")
    try:
        closed_at = _utc(datetime.fromisoformat(str(closed_raw))) if closed_raw else None
    except Exception:
        closed_at = None
    if closed_at is None:
        return

    min_minutes = max(0.0, float(self.simulation_config.get("same_direction_reentry_min_reset_minutes", 3.0)))
    if (_utc(now) - closed_at).total_seconds() < min_minutes * 60.0:
        return

    previous_side = str(guard.get("side") or "").upper()
    if previous_side not in {"CALL", "PUT"}:
        return

    q2 = snapshot.qqq_2m or snapshot.qqq_1m
    q5 = snapshot.qqq_5m
    price = float(snapshot.qqq_quote.price)
    atr = max(0.01, float(q2.atr14 or q5.atr14 or snapshot.qqq_1m.atr14 or 0.01))
    exit_price_raw = guard.get("exit_underlying_price")
    try:
        exit_price = float(exit_price_raw)
    except (TypeError, ValueError):
        exit_price = price

    if previous_side == "CALL":
        reset_move_atr = max(0.0, (exit_price - price) / atr)
        ema20_reset = price <= float(q2.ema20)
        vwap_reset = price <= float(q2.vwap)
    else:
        reset_move_atr = max(0.0, (price - exit_price) / atr)
        ema20_reset = price >= float(q2.ema20)
        vwap_reset = price >= float(q2.vwap)

    reset_atr = max(0.0, float(self.simulation_config.get("same_direction_reentry_reset_atr", 0.35)))
    direction_cleared = side is None or str(side).upper() != previous_side
    price_reset = reset_move_atr >= reset_atr or ema20_reset or vwap_reset
    if not (direction_cleared or price_reset):
        return

    if direction_cleared and not price_reset:
        reset_kind = "direction cleared"
    else:
        reset_kind = (
            f"price reset ({reset_move_atr:.2f} ATR; "
            f"2m EMA20={'yes' if ema20_reset else 'no'}; "
            f"VWAP={'yes' if vwap_reset else 'no'})"
        )

    guard["reset_observed"] = True
    guard["reset_at"] = _utc(now).isoformat()
    guard["reset_kind"] = reset_kind
    self.database.set_state("paper_reentry_guard", json.dumps(guard))
    self.database.record_paper_event(
        _utc(now),
        "REENTRY_RESET",
        None,
        f"{previous_side} re-entry reset observed ({reset_kind}); a future fresh tactical trigger may re-enter.",
        payload=guard,
    )


def apply_v18125_runtime_policy() -> None:
    """Apply the verified v1.8.12.5 managed-entry policy exactly once."""
    if getattr(PaperTradingEngine, "_v18125_runtime_policy_applied", False):
        return
    PaperTradingEngine.process = _process_v18125
    PaperTradingEngine._entry_blockers = _entry_blockers_v18125
    PaperTradingEngine._set_reentry_guard = _set_reentry_guard_v18125
    PaperTradingEngine._observe_reentry_reset = _observe_reentry_reset_v18125
    PaperTradingEngine._v18125_runtime_policy_applied = True
