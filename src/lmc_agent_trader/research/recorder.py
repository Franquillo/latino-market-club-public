from __future__ import annotations

from dataclasses import asdict, is_dataclass
from hashlib import sha256
from datetime import datetime, timezone
from enum import Enum
import json
from typing import Any

from .. import __version__
from ..market_clock import as_eastern
from ..models import AgentDecision, EntrySetupAssessment, LiveMarketSnapshot, PaperEngineResult, ShadowEngineResult
from ..storage import Database
from ..strategy import classify_market_regime, evaluate_entry_setups, select_triggered_setup


def record_research_cycle(
    database: Database,
    snapshot: LiveMarketSnapshot,
    decision: AgentDecision,
    result: PaperEngineResult | None,
    *,
    shadow_result: ShadowEngineResult | None = None,
    strategy_config: dict[str, Any],
    simulation_config: dict[str, Any],
    config_bundle: dict[str, Any] | None = None,
) -> int:
    """Persist the bot's complete decision context, then label older decisions with future price paths.

    The labels are written only after the configured horizon has passed. They are research metadata
    and never feed the live decision that created the record.
    """
    observed_at = _utc(snapshot.collected_at)
    bundle = config_bundle or {
        "strategy": strategy_config,
        "simulation": simulation_config,
    }
    canonical_config = json.dumps(_jsonable(bundle), sort_keys=True, separators=(",", ":"))
    config_hash = sha256(canonical_config.encode("utf-8")).hexdigest()[:16]
    active_profile = database.get_state("active_config_profile", "Custom") or "Custom"
    regime = classify_market_regime(snapshot, strategy_config, now=observed_at)
    history = []
    for row in database.recent_market_snapshot_payloads(30):
        row_time = _payload_time(row)
        if row_time is not None and row_time < observed_at:
            history.append(row)

    assessments = evaluate_entry_setups(
        snapshot,
        decision,
        regime,
        history,
        strategy_config=strategy_config,
        simulation_config=simulation_config,
    )
    triggered = select_triggered_setup(
        assessments,
        require_tactical=bool(simulation_config.get("require_tactical_entry_trigger", True)),
    )
    active = [item for item in assessments if item.state in {"TRIGGERED", "ARMED"}]
    best = max(active or list(assessments), key=lambda item: item.score) if assessments else None
    open_trade = database.get_open_paper_trade()
    result_trade = None if result is None else (result.position or result.closed_trade)
    linked_trade = open_trade or result_trade
    state = _decision_state(decision, result, open_trade is not None)
    side = _opportunity_side(decision, best, linked_trade.side if linked_trade is not None else None)
    selected_setup = (
        triggered.name
        if triggered is not None
        else linked_trade.setup_name
        if linked_trade is not None
        else None
    )

    indicators = {
        "qqq_1m": _jsonable(snapshot.qqq_1m),
        "qqq_2m": _jsonable(snapshot.qqq_2m),
        "qqq_5m": _jsonable(snapshot.qqq_5m),
        "qqq_15m": _jsonable(snapshot.qqq_15m),
        "spy_5m": _jsonable(snapshot.spy_5m),
        "dia_5m": _jsonable(snapshot.dia_5m),
        "iwm_5m": _jsonable(snapshot.iwm_5m),
        "vix": _jsonable(snapshot.vix_quote),
    }
    market = {
        "bullish_market_count": snapshot.bullish_market_count,
        "bearish_market_count": snapshot.bearish_market_count,
        "market_count": len(snapshot.market_health_snapshots),
        "ready_for_analysis": snapshot.ready_for_analysis,
        "checks": _jsonable(snapshot.checks),
        "structure_1m": _jsonable(snapshot.qqq_1m_structure),
        "structure_2m": _jsonable(snapshot.qqq_2m_structure),
        "structure_5m": _jsonable(snapshot.qqq_5m_structure),
        "context_v2": _jsonable(snapshot.context_v2),
        "market_structure_brain": {
            "primary_trend": decision.primary_trend,
            "phase": decision.market_phase,
            "confidence": decision.trend_confidence,
            "structure_intact": decision.trend_structure_intact,
            "invalidation_level": decision.trend_invalidation_level,
            "entry_side": decision.trend_entry_side,
            "entry_ready": decision.trend_entry_ready,
            "waiting_for": decision.trend_waiting_for,
            "reasons": list(decision.trend_reasons),
            "state": decision.market_brain_state,
        },
        "decision_components": {
            "higher_timeframe": decision.context_score,
            "session": decision.session_score,
            "trend": decision.trend_score,
            "execution": decision.execution_score,
            "location": decision.location_score,
            "gex_context": decision.gex_context_score,
            "trade_style": decision.trade_style,
        },
    }
    option = {
        "call_candidate": _jsonable(snapshot.call_candidate),
        "put_candidate": _jsonable(snapshot.put_candidate),
        "option_contract_count": snapshot.option_contract_count,
    }

    reentry_attempt = bool(
        result is not None
        and any("has not reset" in str(item).lower() for item in result.blockers)
    )
    opportunity_class = _opportunity_class(result, shadow_result, reentry_attempt)

    opportunity_id = database.record_opportunity(
        observed_at=observed_at,
        trading_date_et=as_eastern(observed_at).date().isoformat(),
        market_session=snapshot.market_session,
        qqq_price=float(snapshot.qqq_quote.price),
        decision_state=state,
        opportunity_side=side,
        action=decision.action,
        grade=decision.grade,
        confidence=float(decision.confidence),
        call_alignment=float(decision.call_alignment),
        put_alignment=float(decision.put_alignment),
        selected_contract=decision.selected_contract,
        selected_setup=selected_setup,
        best_setup=None if best is None else best.name,
        best_setup_state=None if best is None else best.state,
        best_setup_score=0.0 if best is None else float(best.score),
        regime_name=regime.name,
        regime_confidence=float(regime.confidence),
        paper_action=None if result is None else result.action,
        paper_message=None if result is None else result.message,
        open_trade_id=None if linked_trade is None else linked_trade.id,
        opportunity_class=opportunity_class,
        shadow_action=None if shadow_result is None else shadow_result.action,
        shadow_trade_ids=() if shadow_result is None else (shadow_result.opened_ids + shadow_result.closed_ids),
        reentry_attempt=reentry_attempt,
        app_version=__version__,
        active_profile=active_profile,
        config_hash=config_hash,
        config=bundle,
        reasons=decision.reasons,
        blockers=decision.blockers,
        hard_failures=decision.hard_failures,
        setup_assessments=[asdict(item) for item in assessments],
        indicators=indicators,
        market=market,
        gex=_jsonable(snapshot.gex),
        option=option,
        snapshot=_jsonable(snapshot),
    )
    database.update_opportunity_outcomes(observed_at)
    return opportunity_id



def _opportunity_class(
    result: PaperEngineResult | None,
    shadow_result: ShadowEngineResult | None,
    reentry_attempt: bool,
) -> str:
    if reentry_attempt:
        return "REENTRY_ATTEMPT"
    if result is not None and result.action == "ENTERED":
        return "MANAGED_ENTRY"
    if shadow_result is not None and shadow_result.opened_ids:
        return "SHADOW_ENTRY"
    if result is not None and result.action in {"BLOCKED", "ARMED"}:
        return "REJECTED_OR_ARMED"
    if result is not None and result.action in {"MANAGING", "DATA WATCH", "DATA DEFENSE", "DATA RECOVERY", "SAFETY EXIT PENDING", "KILL EXIT PENDING"}:
        return "MANAGING"
    return "OBSERVATION"


def _decision_state(decision: AgentDecision, result: PaperEngineResult | None, has_open_trade: bool) -> str:
    if result is not None:
        mapping = {
            "ENTERED": "ENTERED",
            "MANAGING": "MANAGING",
            "MANAGEMENT BLOCKED": "MANAGING",
            "DATA WATCH": "MANAGING",
            "DATA DEFENSE": "MANAGING",
            "DATA RECOVERY": "MANAGING",
            "SAFETY EXIT PENDING": "MANAGING",
            "KILL EXIT PENDING": "MANAGING",
            "EXITED": "EXITED",
            "ARMED": "ARMED",
            "BLOCKED": "BLOCKED",
            "PAUSED": "PAUSED",
            "DISABLED": "PAUSED",
        }
        if result.action in mapping:
            return mapping[result.action]
    if has_open_trade:
        return "MANAGING"
    if decision.action in {"PAUSED"} or decision.grade == "PAUSED":
        return "PAUSED"
    if decision.grade == "WATCH":
        return "WATCH"
    if decision.action in {"CALL SETUP", "PUT SETUP"}:
        return "ARMED"
    if decision.action == "WAITING":
        return "WAIT"
    return "REJECTED"


def _opportunity_side(
    decision: AgentDecision,
    best: EntrySetupAssessment | None,
    open_side: str | None,
) -> str:
    if open_side in {"CALL", "PUT"}:
        return open_side
    if best is not None and best.side in {"CALL", "PUT"}:
        return best.side
    if decision.action == "CALL SETUP":
        return "CALL"
    if decision.action == "PUT SETUP":
        return "PUT"
    if decision.call_alignment > decision.put_alignment:
        return "CALL"
    if decision.put_alignment > decision.call_alignment:
        return "PUT"
    return "NONE"


def _payload_time(payload: dict[str, Any]) -> datetime | None:
    raw = payload.get("collected_at")
    if raw is None:
        return None
    try:
        value = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return _utc(value)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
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
