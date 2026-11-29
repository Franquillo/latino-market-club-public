from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from ..data.options import find_option_quote
from ..market_clock import as_eastern
from ..models import AgentDecision, LiveMarketSnapshot, ShadowEngineResult, ShadowTrade
from ..storage.database import Database
from ..strategy.entry_setups import CONTEXT_ONLY_SETUPS, evaluate_entry_setups
from ..strategy.regime import classify_market_regime


class ShadowTradingEngine:
    """Unlimited research simulator with one trade per unique setup episode.

    Shadow trades never call the broker, never consume the managed-paper daily
    allowance, and may overlap. A new shadow trade is opened only after that
    side/setup signal has reset, which prevents repeated decision-loop ticks from
    being counted as independent opportunities.
    """

    _STATE_KEY = "shadow_signal_episodes"

    def __init__(
        self,
        database: Database,
        simulation_config: dict[str, Any],
        option_config: dict[str, Any],
        strategy_config: dict[str, Any] | None = None,
    ):
        self.database = database
        self.simulation_config = simulation_config
        self.option_config = option_config
        self.strategy_config = strategy_config or {}

    def process(
        self,
        snapshot: LiveMarketSnapshot,
        decision: AgentDecision,
        option_chain: dict[str, Any],
        *,
        enabled: bool = True,
    ) -> ShadowEngineResult:
        now = _utc(snapshot.collected_at)
        opened_ids: list[int] = []
        closed_ids: list[int] = []
        messages: list[str] = []

        for trade in self.database.open_shadow_trades():
            closed = self._manage_trade(trade, snapshot, option_chain, now)
            if closed is not None:
                closed_ids.append(closed.id)
                messages.append(f"Shadow #{closed.id} closed: {closed.exit_reason}")

        if not enabled:
            return ShadowEngineResult(
                timestamp=now,
                closed_ids=tuple(closed_ids),
                managing_count=len(self.database.open_shadow_trades()),
                messages=tuple(messages + ["Shadow execution is disabled."]),
            )

        assessments = self._assessments(snapshot, decision, now)
        require_tactical = bool(self.simulation_config.get("require_tactical_entry_trigger", True))
        triggered = [
            item for item in assessments
            if item.state == "TRIGGERED"
            and item.side in {"CALL", "PUT"}
            and (not require_tactical or item.name not in CONTEXT_ONLY_SETUPS)
        ]
        current_keys = {self._signal_key(item.side, item.name) for item in triggered}
        episodes = self._load_episodes()

        # A setup must disappear from the triggered set before a new episode can begin.
        for key, episode in list(episodes.items()):
            if bool(episode.get("active")) and key not in current_keys:
                episode["active"] = False
                episode["reset_at"] = now.isoformat()
                episodes[key] = episode
                self.database.record_shadow_event(
                    now, "SHADOW_SETUP_RESET", None, key,
                    f"{key} reset; the next qualified trigger may open a new shadow trade.",
                )

        rejected = 0
        if snapshot.ready_for_analysis:
            open_signal_keys = self.database.open_shadow_signal_keys()
            for setup in triggered:
                key = self._signal_key(setup.side, setup.name)
                episode = episodes.get(key, {})
                if bool(episode.get("active")) or key in open_signal_keys:
                    continue
                candidate = snapshot.call_candidate if setup.side == "CALL" else snapshot.put_candidate
                blocker = self._basic_entry_blocker(snapshot, candidate, now)
                if blocker is not None:
                    rejected += 1
                    self.database.record_shadow_event(
                        now, "SHADOW_ENTRY_REJECTED", None, key, blocker,
                        payload={"setup": setup.name, "side": setup.side},
                    )
                    continue
                assert candidate is not None
                trade = self._open_trade(snapshot, decision, setup, candidate, now, key)
                opened_ids.append(trade.id)
                open_signal_keys.add(key)
                messages.append(f"Shadow #{trade.id} opened: {trade.side} {trade.setup_name}")
                episodes[key] = {
                    "active": True,
                    "opened_at": now.isoformat(),
                    "last_trade_id": trade.id,
                }
        elif triggered:
            rejected += len(triggered)

        self._save_episodes(episodes)
        managing_count = len(self.database.open_shadow_trades())
        return ShadowEngineResult(
            timestamp=now,
            opened_ids=tuple(opened_ids),
            closed_ids=tuple(closed_ids),
            managing_count=managing_count,
            rejected_count=rejected,
            messages=tuple(messages),
        )

    def _assessments(self, snapshot: LiveMarketSnapshot, decision: AgentDecision, now: datetime):
        regime = classify_market_regime(snapshot, self.strategy_config, now=now)
        history = [
            payload for payload in self.database.recent_market_snapshot_payloads(30)
            if _payload_time(payload) < now
        ]
        return evaluate_entry_setups(
            snapshot,
            decision,
            regime,
            history,
            strategy_config=self.strategy_config,
            simulation_config=self.simulation_config,
        )

    def _basic_entry_blocker(self, snapshot, candidate, now: datetime) -> str | None:
        if candidate is None:
            return "No valid option candidate for the triggered shadow setup."
        if candidate.ask is None or candidate.ask <= 0:
            return "Triggered shadow setup has no executable ask."
        if candidate.bid is None or candidate.bid <= 0:
            return "Triggered shadow setup has no executable bid."
        quote_at = candidate.quote_timestamp
        if quote_at is None:
            return "Triggered shadow setup has no quote timestamp."
        age = (now - _utc(quote_at)).total_seconds()
        max_age = float(
            self.option_config.get(
                "max_option_quote_age_seconds",
                self.option_config.get("max_quote_age_seconds", 15),
            )
        )
        if age > max_age:
            return f"Triggered shadow setup quote is stale ({age:.1f}s)."
        spread = float(candidate.ask) - float(candidate.bid)
        max_spread = float(self.option_config.get("maximum_spread_dollars", self.option_config.get("max_spread_dollars", 0.15)))
        if spread > max_spread:
            return f"Triggered shadow setup spread ${spread:.2f} exceeds ${max_spread:.2f}."
        return None

    def _open_trade(self, snapshot, decision, setup, candidate, now: datetime, signal_key: str) -> ShadowTrade:
        entry = float(candidate.ask)
        quantity = int(self.simulation_config.get("shadow_contracts_per_trade", self.simulation_config.get("contracts_per_trade", 2)))
        stop_pct = float(self.simulation_config.get("premium_stop_percent", 0.25))
        initial_stop = _round_cent(max(0.01, entry * (1.0 - stop_pct)))
        fee = float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * quantity
        regime = classify_market_regime(snapshot, self.strategy_config, now=now)
        structure_exit = self._structure_exit(snapshot, setup.side)
        metadata = {
            "research_only": True,
            "unlimited_daily_count": True,
            "episode_deduplication": True,
            "fill_model": "ask_to_enter_bid_to_exit",
            "structure_exit_price": structure_exit,
            "agent_grade": decision.grade,
            "agent_confidence": decision.confidence,
            "market_phase": decision.market_phase,
            "primary_trend": decision.primary_trend,
        }
        trade = self.database.open_shadow_trade(
            signal_key=signal_key,
            side=setup.side,
            setup_name=setup.name,
            regime_name=regime.name,
            regime_confidence=regime.confidence,
            option_symbol=candidate.symbol,
            option_description=candidate.description,
            strike=candidate.strike,
            expiration_date=candidate.expiration_date,
            days_to_expiration=candidate.days_to_expiration,
            quantity=quantity,
            opened_at=now,
            trading_date_et=as_eastern(now).date().isoformat(),
            entry_underlying_price=snapshot.qqq_quote.price,
            entry_option_price=entry,
            initial_stop_option_price=initial_stop,
            entry_fee=fee,
            entry_reason=f"{setup.display_name} | {setup.reason} | {setup.trigger_detail}",
            option_bid=candidate.bid,
            option_ask=candidate.ask,
            quote_at=candidate.quote_timestamp,
            metadata=metadata,
        )
        self.database.record_shadow_event(
            now, "SHADOW_ENTRY", trade.id, signal_key,
            f"Research-only {trade.side} shadow entry at ask ${entry:.2f}; setup {trade.setup_name}; no daily count consumed.",
            payload=metadata,
        )
        return trade

    def _manage_trade(
        self,
        trade: ShadowTrade,
        snapshot: LiveMarketSnapshot,
        option_chain: dict[str, Any],
        now: datetime,
    ) -> ShadowTrade | None:
        quote = find_option_quote(option_chain, trade.option_symbol, now=now, config=self.option_config)
        if quote is None or quote.bid is None:
            return None
        bid = float(quote.bid)
        next_stop = self._profit_lock_stop(trade, bid)
        trade = self.database.update_shadow_trade(
            trade.id,
            option_bid=bid,
            option_ask=quote.ask,
            quote_at=quote.quote_timestamp,
            current_stop=next_stop,
        )
        reason = self._exit_reason(trade, snapshot, bid, now)
        if reason is None:
            return None
        fee = float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity
        closed = self.database.close_shadow_trade(
            trade.id,
            closed_at=now,
            exit_underlying_price=snapshot.qqq_quote.price,
            exit_option_price=bid,
            exit_reason=reason,
            exit_fee=fee,
        )
        self.database.record_shadow_event(
            now, "SHADOW_EXIT", closed.id, closed.signal_key,
            f"Shadow trade closed at bid ${bid:.2f}: {reason}",
            payload={"realized_pnl": closed.realized_pnl},
        )
        return closed

    def _profit_lock_stop(self, trade: ShadowTrade, bid: float) -> float:
        risk = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
        peak = max(trade.highest_option_bid, bid)
        progress_r = (peak - trade.entry_option_price) / risk
        stop = trade.current_stop_option_price
        ladder = self.simulation_config.get("profit_lock_ladder") or [
            {"trigger_r": 1.0, "lock": "fee_adjusted_breakeven"},
            {"trigger_r": 1.5, "lock_r": 0.5},
            {"trigger_r": 2.0, "lock_r": 1.0},
            {"trigger_r": 3.0, "lock_r": 2.0},
        ]
        for level in ladder:
            try:
                trigger = float(level.get("trigger_r"))
            except (TypeError, ValueError, AttributeError):
                continue
            if progress_r + 1e-9 < trigger:
                continue
            if str(level.get("lock", "lock_r")) == "fee_adjusted_breakeven":
                fee = float(self.simulation_config.get("per_contract_fee_dollars", 0.65))
                candidate = trade.entry_option_price + (fee * 2.0) / (100.0 * max(1, trade.quantity))
            else:
                candidate = trade.entry_option_price + float(level.get("lock_r", 0.0)) * risk
            stop = max(stop, candidate)
        return _round_cent(stop)

    def _exit_reason(self, trade: ShadowTrade, snapshot: LiveMarketSnapshot, bid: float, now: datetime) -> str | None:
        minutes_before_close = int(self.simulation_config.get("force_exit_minutes_before_close", 15))
        if snapshot.session_close is not None and now >= _utc(snapshot.session_close) - timedelta(minutes=minutes_before_close):
            return f"SHADOW SESSION EXIT — {minutes_before_close} minutes before close"
        if bid <= trade.current_stop_option_price:
            return f"SHADOW PREMIUM STOP — bid ${bid:.2f} <= stop ${trade.current_stop_option_price:.2f}"
        structure_exit = trade.metadata.get("structure_exit_price")
        structure = snapshot.qqq_5m_structure
        if structure_exit is not None and structure is not None and structure.latest_completed_close is not None:
            close = float(structure.latest_completed_close)
            if trade.side == "CALL" and close <= float(structure_exit):
                return f"SHADOW 5M STRUCTURE BREAK — close ${close:.2f} <= ${float(structure_exit):.2f}"
            if trade.side == "PUT" and close >= float(structure_exit):
                return f"SHADOW 5M STRUCTURE BREAK — close ${close:.2f} >= ${float(structure_exit):.2f}"
        max_minutes = int(self.simulation_config.get("shadow_max_hold_minutes", 45))
        held = (now - _utc(trade.opened_at)).total_seconds() / 60.0
        if held >= max_minutes:
            return f"SHADOW TIME EXIT — {held:.0f} minutes held"
        return None

    def _structure_exit(self, snapshot: LiveMarketSnapshot, side: str) -> float | None:
        structure = snapshot.qqq_5m_structure
        if structure is None:
            return None
        buffer = max(0.0, snapshot.qqq_5m.atr14 * float(self.simulation_config.get("structure_buffer_atr_multiple", 0.10)))
        if side == "CALL" and structure.latest_higher_low is not None:
            return _round_cent(float(structure.latest_higher_low) - buffer)
        if side == "PUT" and structure.latest_lower_high is not None:
            return _round_cent(float(structure.latest_lower_high) + buffer)
        return None

    @staticmethod
    def _signal_key(side: str, setup_name: str) -> str:
        return f"{side}|{setup_name}"

    def _load_episodes(self) -> dict[str, dict[str, Any]]:
        raw = self.database.get_state(self._STATE_KEY, "{}")
        try:
            value = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _save_episodes(self, episodes: dict[str, dict[str, Any]]) -> None:
        # Keep state compact across long test periods.
        ordered = sorted(
            episodes.items(),
            key=lambda item: str(item[1].get("opened_at") or item[1].get("reset_at") or ""),
            reverse=True,
        )[:100]
        self.database.set_state(self._STATE_KEY, json.dumps(dict(ordered)))


def _payload_time(value: dict[str, Any]) -> datetime:
    raw = value.get("collected_at") if isinstance(value, dict) else None
    try:
        return _utc(datetime.fromisoformat(str(raw)))
    except Exception:
        return datetime.min.replace(tzinfo=timezone.utc)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _round_cent(value: float | Decimal) -> float:
    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    return float(decimal_value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
