from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from ..data.options import find_option_quote
from ..enums import InstrumentType, OrderType, TradingMode
from ..market_clock import as_eastern
from ..models import (
    AgentDecision,
    EntrySetupAssessment,
    LiveMarketSnapshot,
    OptionCandidate,
    PaperEngineResult,
    PaperTrade,
    RiskState,
    TradeIntent,
)
from ..risk.governor import RiskGovernor
from ..storage.database import Database
from ..strategy.defense import defense_stop_price, evaluate_trade_defense
from ..strategy.entry_setups import evaluate_entry_setups, select_triggered_setup
from ..strategy.regime import classify_market_regime


class PaperTradingEngine:
    """Configurable multi-contract simulator with premium-risk and 5-minute structure exits.

    The engine has no broker order methods. Entry fills use the option ask and
    exit fills use the option bid. Winners have no fixed profit target.
    """

    def __init__(
        self,
        database: Database,
        risk_config: dict[str, Any],
        simulation_config: dict[str, Any],
        option_config: dict[str, Any],
        strategy_config: dict[str, Any] | None = None,
    ):
        self.database = database
        self.risk_config = risk_config
        self.simulation_config = simulation_config
        self.option_config = option_config
        self.strategy_config = strategy_config or {}
        self.risk_governor = RiskGovernor(risk_config, TradingMode.SIMULATED)
        self._last_mark_at: dict[int, datetime] = {}

    def process(
        self,
        snapshot: LiveMarketSnapshot,
        decision: AgentDecision,
        option_chain: dict[str, Any],
        *,
        kill_switch_active: bool,
        enabled: bool = True,
    ) -> PaperEngineResult:
        now = _utc(snapshot.collected_at)
        self._capture_post_exit_quotes(snapshot, option_chain, now)
        open_trade = self.database.get_open_paper_trade()

        if open_trade is not None:
            return self._manage_open_trade(
                open_trade,
                snapshot,
                option_chain,
                kill_switch_active=kill_switch_active,
            )

        if not enabled:
            return PaperEngineResult(now, "DISABLED", "Paper automation is disabled.")
        if kill_switch_active:
            return PaperEngineResult(now, "PAUSED", "Kill switch blocks new paper entries.")
        if decision.action not in {"CALL SETUP", "PUT SETUP"}:
            self._observe_reentry_reset(None, None, now)
            return PaperEngineResult(now, "FLAT", f"No entry: agent action is {decision.action}.")

        side = "CALL" if decision.action == "CALL SETUP" else "PUT"
        candidate = snapshot.call_candidate if side == "CALL" else snapshot.put_candidate
        if candidate is None:
            return PaperEngineResult(now, "BLOCKED", f"No valid nearest ITM/ATM or one-strike deeper ITM {side.lower()} contract.")
        if decision.selected_contract and decision.selected_contract != candidate.symbol:
            return PaperEngineResult(now, "BLOCKED", "Decision and selected contract do not match.")

        regime = classify_market_regime(snapshot, self.strategy_config, now=now)
        history_payloads = [
            row for row in self.database.recent_market_snapshot_payloads(20)
            if _payload_time(row) < now
        ]
        modular_entry_enabled = (
            bool(self.simulation_config.get("trend_follow_entry_enabled", True))
            or bool(self.simulation_config.get("entry_library_enabled", False))
        )
        if modular_entry_enabled:
            setup_assessments = evaluate_entry_setups(
                snapshot, decision, regime, history_payloads,
                strategy_config=self.strategy_config,
                simulation_config=self.simulation_config,
            )
            require_tactical = bool(self.simulation_config.get("require_tactical_entry_trigger", True))
            selected_setup = select_triggered_setup(
                setup_assessments, require_tactical=require_tactical
            )
            if selected_setup is None:
                armed = [item for item in setup_assessments if item.state == "ARMED"]
                context_triggered = [
                    item for item in setup_assessments
                    if item.triggered and item.name in {"MARKET_STRUCTURE_BRAIN", "TREND_FOLLOW"}
                ]
                best = max(armed or context_triggered or list(setup_assessments), key=lambda item: item.score)
                waiting = best.waiting_for
                if require_tactical and context_triggered:
                    waiting = "a tactical execution trigger (pullback, reclaim, retest, squeeze, or level rejection)"
                trigger_message = (
                    f"{regime.name} ({regime.confidence:.0f}%): {best.display_name} {best.state.lower()} — "
                    f"{best.reason}" + (f". Waiting for: {waiting}" if waiting else "")
                )
                self._observe_reentry_reset(side, None, now)
                self.database.record_paper_event(
                    now, "SETUP_ARMED", None, trigger_message,
                    payload={"regime": regime.name, "setups": [item.__dict__ for item in setup_assessments]},
                )
                return PaperEngineResult(now, "ARMED", trigger_message)
            trigger_message = f"{selected_setup.display_name}: {selected_setup.reason}; {selected_setup.trigger_detail}"
        else:
            trigger_ok, trigger_message = self._entry_trigger(snapshot, decision, side)
            if not trigger_ok:
                self.database.record_paper_event(now, "SETUP_ARMED", None, trigger_message)
                return PaperEngineResult(now, "ARMED", trigger_message)
            selected_setup = EntrySetupAssessment(
                "LEGACY_TRIGGER", "Legacy qualified trigger", side, "TRIGGERED", 100.0, trigger_message, trigger_detail=trigger_message
            )
            setup_assessments = (selected_setup,)

        self._observe_reentry_reset(side, selected_setup.name, now)

        blockers = self._entry_blockers(
            snapshot, candidate, side, kill_switch_active, decision=decision, selected_setup=selected_setup.name
        )
        if blockers:
            event_type = "REENTRY_BLOCKED" if any("has not reset" in item.lower() for item in blockers) else "ENTRY_BLOCKED"
            self.database.record_paper_event(now, event_type, None, "; ".join(blockers))
            return PaperEngineResult(
                now,
                "BLOCKED",
                "Paper entry rejected by risk controls.",
                blockers=tuple(blockers),
            )

        entry = float(candidate.ask or 0.0)
        quantity = int(self.simulation_config.get("contracts_per_trade", 1))
        stop_pct = float(self.simulation_config.get("premium_stop_percent", 0.25))
        initial_stop = _round_cent(max(0.01, entry * (1.0 - stop_pct)))
        risk_per_share = entry - initial_stop
        fee_per_contract = float(self.simulation_config.get("per_contract_fee_dollars", 0.65))
        fee = fee_per_contract * quantity
        max_risk = round(risk_per_share * 100.0 * quantity + fee * 2.0, 2)
        now_et = as_eastern(now)
        week_start = (now_et.date() - timedelta(days=now_et.weekday())).isoformat()
        entry_reason = f"{selected_setup.display_name} | {selected_setup.reason} | " + " | ".join(decision.reasons[:6])
        structure = self._structure_candidate(snapshot, side)

        trade = self.database.open_paper_trade(
            side=side,
            option_symbol=candidate.symbol,
            option_description=candidate.description,
            strike=candidate.strike,
            expiration_date=candidate.expiration_date,
            days_to_expiration=candidate.days_to_expiration,
            quantity=quantity,
            opened_at=now,
            trading_date_et=now_et.date().isoformat(),
            trading_week_et=week_start,
            entry_underlying_price=snapshot.qqq_quote.price,
            entry_option_price=entry,
            initial_stop_option_price=initial_stop,
            target_option_price=0.0,
            entry_reason=entry_reason,
            max_risk_dollars=max_risk,
            entry_fee=fee,
            option_bid=candidate.bid,
            option_ask=candidate.ask,
            quote_at=candidate.quote_timestamp,
            structure_kind=None if structure is None else structure[0],
            structure_reference_price=None if structure is None else structure[1],
            structure_exit_price=None if structure is None else structure[2],
            structure_confirmed_at=None if structure is None else structure[3],
            setup_name=selected_setup.name,
            regime_name=regime.name,
            regime_confidence=regime.confidence,
            metadata={
                "fill_model": "ask_to_enter_bid_to_exit",
                "selection_rule": "nearest_valid_ITM_or_ATM_then_one_strike_deeper_ITM",
                "exit_model": "premium_stop_plus_confirmed_5m_structure",
                "fixed_profit_target": False,
                "agent_confidence": decision.confidence,
                "agent_grade": decision.grade,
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
                },
                "call_weighted_score": decision.call_alignment,
                "put_weighted_score": decision.put_alignment,
                "hard_rules_passed": decision.hard_rules_passed,
                "hard_failures": list(decision.hard_failures),
                "decision_components": {
                    "higher_timeframe": decision.context_score,
                    "session": decision.session_score,
                    "trend": decision.trend_score,
                    "execution": decision.execution_score,
                    "location": decision.location_score,
                    "gex_context": decision.gex_context_score,
                    "trade_style": decision.trade_style,
                },
                "market_context_v2": None if snapshot.context_v2 is None else {
                    "overall_direction": snapshot.context_v2.overall_direction,
                    "overall_score": snapshot.context_v2.overall_score,
                    "higher_timeframe_score": snapshot.context_v2.higher_timeframe_score,
                    "session_score": snapshot.context_v2.session_score,
                    "execution_score": snapshot.context_v2.execution_score,
                    "alignment_label": snapshot.context_v2.alignment_label,
                    "trade_style": snapshot.context_v2.trade_style,
                    "compression_timeframes": list(snapshot.context_v2.compression_timeframes),
                    "squeeze_fired_timeframes": list(snapshot.context_v2.squeeze_fired_timeframes),
                },
                "setup_name": selected_setup.name,
                "setup_score": selected_setup.score,
                "setup_trigger": selected_setup.trigger_detail,
                "regime_name": regime.name,
                "regime_confidence": regime.confidence,
                "regime_reasons": list(regime.reasons),
                "setup_assessments": [item.__dict__ for item in setup_assessments],
            },
        )
        if structure is not None:
            self.database.record_paper_event(
                now,
                "STRUCTURE_ARMED",
                trade.id,
                self._structure_message(side, structure[1], structure[2]),
            )
        self._record_mark(trade, snapshot, phase="ENTRY", option_bid=candidate.bid, option_ask=candidate.ask)
        return PaperEngineResult(
            now,
            "ENTERED",
            f"Paper bought {quantity} {candidate.friendly_name} contracts at ask ${entry:.2f}; setup {selected_setup.display_name}; regime {regime.name}; no fixed profit target.",
            position=trade,
        )

    def manual_close(
        self,
        snapshot: LiveMarketSnapshot,
        option_chain: dict[str, Any],
        reason: str = "MANUAL PAPER EXIT",
    ) -> PaperEngineResult:
        trade = self.database.get_open_paper_trade()
        now = _utc(snapshot.collected_at)
        if trade is None:
            return PaperEngineResult(now, "FLAT", "No open paper position.")
        quote = find_option_quote(option_chain, trade.option_symbol, now=now, config=self.option_config)
        if quote is None or quote.bid is None:
            return PaperEngineResult(
                now,
                "BLOCKED",
                "Held option has no fresh executable bid; manual paper exit not fabricated.",
                position=trade,
            )
        self._record_mark(trade, snapshot, phase="PRE_EXIT", option_bid=quote.bid, option_ask=quote.ask)
        closed = self.database.close_paper_trade(
            trade.id,
            closed_at=now,
            exit_underlying_price=snapshot.qqq_quote.price,
            exit_option_price=float(quote.bid),
            exit_reason=reason,
            exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
        )
        self._set_reentry_guard(closed)
        self._record_mark(closed, snapshot, phase="EXIT", option_bid=quote.bid, option_ask=quote.ask, exit_reason=reason)
        return PaperEngineResult(now, "EXITED", reason, closed_trade=closed)

    def _entry_trigger(
        self,
        snapshot: LiveMarketSnapshot,
        decision: AgentDecision,
        side: str,
    ) -> tuple[bool, str]:
        if not bool(self.simulation_config.get("entry_trigger_enabled", False)):
            return True, "Immediate qualified-setup trigger"
        history = self.database.recent_market_snapshots(
            int(self.simulation_config.get("breakout_lookback_snapshots", 5)) + 4
        )
        current_at = _utc(snapshot.collected_at)
        history = [
            row for row in history
            if datetime.fromisoformat(str(row["collected_at"])).astimezone(timezone.utc) < current_at
        ]
        price = float(snapshot.qqq_quote.price)
        ema9 = float(snapshot.qqq_1m.ema9)
        tolerance = float(self.simulation_config.get("pullback_ema_tolerance_percent", 0.15)) / 100.0
        previous = history[0] if history else None

        if side == "CALL":
            near_ema = abs(price / ema9 - 1.0) <= tolerance and price >= ema9
            reclaim = bool(previous) and float(previous["qqq_price"]) <= float(previous["qqq_ema9_1m"]) and price > ema9
        else:
            near_ema = abs(price / ema9 - 1.0) <= tolerance and price <= ema9
            reclaim = bool(previous) and float(previous["qqq_price"]) >= float(previous["qqq_ema9_1m"]) and price < ema9
        if reclaim:
            return True, f"{side} pullback/reclaim trigger confirmed at 1m EMA9"
        if near_ema:
            return True, f"{side} pullback held within {tolerance*100:.2f}% of 1m EMA9"

        lookback = history[: int(self.simulation_config.get("breakout_lookback_snapshots", 5))]
        prices = [float(row["qqq_price"]) for row in lookback]
        adx = snapshot.qqq_5m.adx14 or 0.0
        rvol = snapshot.qqq_5m.relative_volume or 0.0
        min_adx = float(self.simulation_config.get("breakout_requires_adx", 25.0))
        min_rvol = float(self.simulation_config.get("breakout_requires_rvol", 0.9))
        strong = str(decision.grade).startswith("STRONG")
        if prices and strong and adx >= min_adx and rvol >= min_rvol:
            if side == "CALL" and price > max(prices):
                return True, f"CALL breakout continuation above recent range (ADX {adx:.1f}, RVOL {rvol:.2f})"
            if side == "PUT" and price < min(prices):
                return True, f"PUT breakout continuation below recent range (ADX {adx:.1f}, RVOL {rvol:.2f})"
        return False, (
            f"{side} setup armed — waiting for 1m EMA9 pullback/reclaim or strong breakout continuation "
            f"(price ${price:.2f}, EMA9 ${ema9:.2f}, ADX {adx:.1f}, RVOL {rvol:.2f})"
        )

    def _entry_blockers(
        self,
        snapshot: LiveMarketSnapshot,
        candidate: OptionCandidate,
        side: str,
        kill_switch_active: bool,
        *,
        decision: AgentDecision,
        selected_setup: str,
    ) -> list[str]:
        now = _utc(snapshot.collected_at)
        now_et = as_eastern(now)
        week_start = (now_et.date() - timedelta(days=now_et.weekday())).isoformat()
        trading_date = now_et.date().isoformat()
        green_day = self.database.paper_green_day_state_for_date(trading_date)
        state = RiskState(
            open_positions=1 if self.database.get_open_paper_trade() else 0,
            trades_today=self.database.paper_trades_today(trading_date),
            consecutive_losses=self.database.consecutive_paper_losses_for_date(trading_date),
            daily_pnl=self.database.paper_pnl_for_date(trading_date),
            weekly_pnl=self.database.paper_pnl_for_week(week_start),
            daily_peak_pnl=float(green_day["daily_peak_pnl"]),
            losses_since_daily_peak=int(green_day["losses_since_daily_peak"]),
            best_trade_r_today=float(green_day["best_trade_r_today"]),
            kill_switch_active=kill_switch_active,
        )
        entry = float(candidate.ask or 0.0)
        quantity = int(self.simulation_config.get("contracts_per_trade", 1))
        stop_pct = float(self.simulation_config.get("premium_stop_percent", 0.25))
        stop = max(0.01, entry * (1.0 - stop_pct))
        intent = TradeIntent(
            symbol="QQQ",
            instrument=InstrumentType.LONG_CALL if side == "CALL" else InstrumentType.LONG_PUT,
            quantity=quantity,
            order_type=OrderType.LIMIT,
            entry_price=entry,
            stop_price=stop,
            target_price=entry,
            quote_timestamp=candidate.quote_timestamp or now,
            option_bid=candidate.bid,
            option_ask=candidate.ask,
        )
        risk_decision = self.risk_governor.evaluate(intent, state, now=now)
        self.database.record_risk_decision(risk_decision, created_at=now)
        blockers = list(risk_decision.reasons)

        fee = float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * quantity
        planned_risk = (entry - stop) * 100.0 * quantity + fee * 2.0
        max_risk = float(self.risk_config.get("max_risk_per_trade_dollars", 75.0))
        if planned_risk > max_risk + 1e-8:
            blockers.append(f"Planned risk ${planned_risk:.2f} exceeds ${max_risk:.2f}")

        managed_limit = int(
            self.simulation_config.get(
                "managed_daily_trade_limit",
                self.simulation_config.get("extended_daily_trade_limit", 25),
            )
        )
        trades_today = state.trades_today
        if trades_today >= managed_limit:
            blockers.append(f"Managed paper daily safety ceiling reached ({managed_limit} trades)")

        reentry_blocker = self._reentry_blocker(side, selected_setup)
        if reentry_blocker is not None:
            blockers.append(reentry_blocker)

        blockers.extend(self._anti_chase_blockers(snapshot, side, selected_setup))

        cooldown = int(self.simulation_config.get("minimum_minutes_between_trades", 5))
        last_exit = self.database.last_paper_exit_at()
        if last_exit is not None and (now - _utc(last_exit)).total_seconds() < cooldown * 60:
            blockers.append(f"Trade cooldown is {cooldown} minutes")
        if not snapshot.ready_for_analysis:
            blockers.append("Data gate is not passed")
        return blockers

    def _anti_chase_blockers(
        self,
        snapshot: LiveMarketSnapshot,
        side: str,
        selected_setup: str,
    ) -> list[str]:
        """Block genuinely exhausted entries without letting 1m noise veto trends.

        v1.8.5 makes 2m the primary fast execution timeframe. The 1m chart is
        retained as a micro-timing confirmation, while 5m structure and the
        classified regime decide whether a valid pullback/retest deserves more
        extension room. A single hot 1m RSI print can no longer veto an A+
        opening-drive/trend continuation by itself.
        """
        if not bool(self.simulation_config.get("anti_chase_enabled", True)):
            return []

        q1 = snapshot.qqq_1m
        q2 = snapshot.qqq_2m or q1
        q5 = snapshot.qqq_5m
        price = float(snapshot.qqq_quote.price)
        ema9 = float(q2.ema9)
        atr = max(0.01, float(q2.atr14 or q5.atr14 or q1.atr14 or 0.01))
        directional_extension_atr = (
            (price - ema9) / atr if side == "CALL" else (ema9 - price) / atr
        )

        regime = classify_market_regime(snapshot, self.strategy_config, now=_utc(snapshot.collected_at))
        reset_confirmed_setups = {
            "EMA_PULLBACK",
            "VWAP_RECLAIM",
            "BREAKOUT_RETEST",
            "FAILED_RETEST_CONTINUATION",
            "OPENING_RANGE_RETEST",
            "SQUEEZE_RELEASE",
        }
        bullish_trend_regimes = {
            "OPENING_DRIVE_UP", "TREND_UP", "SHORT_SQUEEZE", "SQUEEZE_EXPANSION_UP"
        }
        bearish_trend_regimes = {
            "OPENING_DRIVE_DOWN", "TREND_DOWN", "BEAR_CASCADE", "SQUEEZE_EXPANSION_DOWN"
        }
        directional_trend = (
            side == "CALL" and regime.name in bullish_trend_regimes
        ) or (
            side == "PUT" and regime.name in bearish_trend_regimes
        )
        trend_reset = directional_trend and selected_setup in reset_confirmed_setups

        # Standard environments remain conservative. Confirmed resets inside a
        # strong directional regime get materially more room because overbought/
        # oversold readings are normal during expansion, not automatic reversals.
        if trend_reset:
            primary_threshold = float(self.simulation_config.get("anti_chase_trend_reset_2m_rsi_threshold", 80.0))
            confirm_threshold = float(self.simulation_config.get("anti_chase_trend_reset_1m_rsi_threshold", 75.0))
            extension_limit = float(self.simulation_config.get("anti_chase_trend_reset_extension_atr", 1.0))
        else:
            primary_threshold = float(self.simulation_config.get("anti_chase_rsi_threshold", 72.0))
            confirm_threshold = float(self.simulation_config.get("anti_chase_1m_confirmation_rsi_threshold", 70.0))
            extension_limit = float(self.simulation_config.get("anti_chase_min_pullback_atr", 0.20))

        rsi2 = None if q2.rsi14 is None else float(q2.rsi14)
        rsi1 = None if q1.rsi14 is None else float(q1.rsi14)
        if side == "CALL":
            primary_extreme = rsi2 is not None and rsi2 >= primary_threshold
            micro_confirms = rsi1 is not None and rsi1 >= confirm_threshold
        else:
            primary_extreme = rsi2 is not None and rsi2 <= 100.0 - primary_threshold
            micro_confirms = rsi1 is not None and rsi1 <= 100.0 - confirm_threshold
        dual_timeframe_exhaustion = primary_extreme and micro_confirms

        # A continuation label is not proof that location is good. On Aug. 18
        # the managed engine correctly read a bearish tape but sold into 5m/15m
        # exhaustion twice. Require a reset before continuing when BOTH durable
        # execution/context timeframes are already pinned at an extreme.
        continuation_setups = {
            "BREAKOUT_RETEST",
            "FAILED_RETEST_CONTINUATION",
            "SQUEEZE_RELEASE",
        }
        # BREAKOUT_RETEST/SQUEEZE_RELEASE can still be pure momentum chases.
        # FAILED_RETEST_CONTINUATION contains stronger reset evidence, so it
        # only gets the durable-timeframe veto when 2m is also truly extreme.
        hard_exhaustion_setups = {"BREAKOUT_RETEST", "SQUEEZE_RELEASE"}
        q15 = snapshot.qqq_15m
        rsi5 = None if q5.rsi14 is None else float(q5.rsi14)
        rsi15 = None if q15 is None or q15.rsi14 is None else float(q15.rsi14)
        htf5_threshold = float(self.simulation_config.get("anti_chase_5m_extreme_rsi_threshold", 25.0))
        htf15_threshold = float(self.simulation_config.get("anti_chase_15m_extreme_rsi_threshold", 20.0))
        if side == "CALL":
            higher_timeframe_exhaustion = (
                rsi5 is not None and rsi15 is not None
                and rsi5 >= 100.0 - htf5_threshold
                and rsi15 >= 100.0 - htf15_threshold
            )
        else:
            higher_timeframe_exhaustion = (
                rsi5 is not None and rsi15 is not None
                and rsi5 <= htf5_threshold
                and rsi15 <= htf15_threshold
            )

        nearby_level: tuple[str, float] | None = None
        gex = snapshot.gex
        if gex is not None:
            candidates: list[tuple[str, float]] = []
            if side == "CALL":
                for label, value in (("call wall", gex.call_wall), ("gamma magnet", gex.magnet_strike)):
                    if value is not None and float(value) >= price:
                        candidates.append((label, float(value)))
            else:
                for label, value in (("put wall", gex.put_wall), ("gamma magnet", gex.magnet_strike)):
                    if value is not None and float(value) <= price:
                        candidates.append((label, float(value)))
            if candidates:
                nearby_level = min(candidates, key=lambda item: abs(item[1] - price))
        wall_buffer_atr = float(self.simulation_config.get("anti_chase_wall_buffer_atr", 0.35))
        near_wall = nearby_level is not None and abs(nearby_level[1] - price) <= wall_buffer_atr * atr

        blockers: list[str] = []
        if dual_timeframe_exhaustion and (directional_extension_atr >= extension_limit or near_wall):
            details = [
                f"2m RSI {rsi2:.0f} confirmed by 1m RSI {rsi1:.0f}",
                f"price is {directional_extension_atr:.2f} ATR beyond 2m EMA9",
                f"regime {regime.name}",
                f"setup {selected_setup}",
            ]
            if trend_reset:
                details.append("trend/retest allowance already applied")
            if near_wall and nearby_level is not None:
                details.append(f"near {nearby_level[0]} ${nearby_level[1]:.2f}")
            blockers.append("Anti-chase protection — confirmed exhaustion veto: " + "; ".join(details))

        if side == "CALL":
            failed_retest_fast_extreme = rsi2 is not None and rsi2 >= float(
                self.simulation_config.get("anti_chase_rsi_threshold", 72.0)
            )
        else:
            failed_retest_fast_extreme = rsi2 is not None and rsi2 <= 100.0 - float(
                self.simulation_config.get("anti_chase_rsi_threshold", 72.0)
            )
        durable_exhaustion_veto = higher_timeframe_exhaustion and (
            selected_setup in hard_exhaustion_setups
            or (selected_setup == "FAILED_RETEST_CONTINUATION" and failed_retest_fast_extreme)
        )
        if durable_exhaustion_veto:
            blockers.append(
                "Anti-chase protection — higher-timeframe exhaustion veto: "
                f"{selected_setup} {side} continuation is chasing an already exhausted move "
                f"(2m RSI {rsi2:.1f}, 5m RSI {rsi5:.1f}, 15m RSI {rsi15:.1f}). "
                "Wait for the tactical trigger to clear/reset before re-entry."
            )

        day_high = snapshot.qqq_quote.day_high
        day_low = snapshot.qqq_quote.day_low
        extreme_buffer_atr = float(self.simulation_config.get("anti_chase_day_extreme_buffer_atr", 0.25))
        min_extreme_extension = float(self.simulation_config.get("anti_chase_day_extreme_min_extension_atr", 0.05))
        near_day_extreme = False
        extreme_label = ""
        extreme_price = None
        if side == "CALL" and day_high is not None:
            near_day_extreme = 0.0 <= float(day_high) - price <= extreme_buffer_atr * atr
            extreme_label, extreme_price = "session high", float(day_high)
        elif side == "PUT" and day_low is not None:
            near_day_extreme = 0.0 <= price - float(day_low) <= extreme_buffer_atr * atr
            extreme_label, extreme_price = "session low", float(day_low)

        if (
            near_day_extreme
            and (selected_setup not in reset_confirmed_setups or selected_setup in hard_exhaustion_setups)
            and directional_extension_atr >= min_extreme_extension
        ):
            blockers.append(
                "Anti-chase protection — day-extreme veto: "
                f"{side} entry is within {extreme_buffer_atr:.2f} ATR of the {extreme_label} "
                f"${extreme_price:.2f}, {directional_extension_atr:.2f} ATR beyond 2m EMA9, "
                f"and {selected_setup} has resumed in the trend direction without enough location reset"
            )
        return blockers

    def _capture_post_exit_quotes(
        self,
        snapshot: LiveMarketSnapshot,
        option_chain: dict[str, Any],
        now: datetime,
    ) -> None:
        if not bool(self.simulation_config.get("post_exit_quote_capture_enabled", True)):
            return
        raw_horizons = self.simulation_config.get("post_exit_quote_horizons_minutes", [5, 10, 15])
        try:
            horizons = sorted({int(value) for value in raw_horizons if int(value) > 0})
        except Exception:
            horizons = [5, 10, 15]
        if not horizons:
            return
        tolerance = max(0.0, float(self.simulation_config.get("post_exit_quote_capture_tolerance_seconds", 90)))
        recent = self.database.recent_closed_paper_trades_since(
            now - timedelta(minutes=max(horizons), seconds=tolerance + 5)
        )
        for trade in recent:
            if trade.closed_at is None:
                continue
            recorded = self.database.recorded_post_exit_horizons(trade.id)
            for horizon in horizons:
                if horizon in recorded:
                    continue
                target = _utc(trade.closed_at) + timedelta(minutes=horizon)
                if now < target or now > target + timedelta(seconds=tolerance):
                    continue
                quote = find_option_quote(option_chain, trade.option_symbol, now=now, config=self.option_config)
                if quote is None or quote.bid is None:
                    continue
                created = self.database.record_post_exit_quote(
                    trade.id,
                    horizon_minutes=horizon,
                    target_at=target,
                    captured_at=now,
                    qqq_price=float(snapshot.qqq_quote.price),
                    option_bid=float(quote.bid),
                    option_ask=None if quote.ask is None else float(quote.ask),
                    quote_at=quote.quote_timestamp,
                )
                if created:
                    risk = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
                    hypothetical_pnl = (
                        (float(quote.bid) - trade.entry_option_price) * 100.0 * trade.quantity
                        - trade.entry_fee
                        - float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity
                    )
                    hypothetical_r = hypothetical_pnl / max(0.01, trade.max_risk_dollars)
                    self.database.record_paper_event(
                        now,
                        "POST_EXIT_QUOTE_CAPTURED",
                        trade.id,
                        f"{horizon}m post-exit option bid ${float(quote.bid):.2f}; hypothetical P&L ${hypothetical_pnl:.2f} ({hypothetical_r:+.2f}R).",
                        payload={"horizon_minutes": horizon, "option_bid": quote.bid, "option_ask": quote.ask},
                    )

    def _manage_open_trade(
        self,
        trade: PaperTrade,
        snapshot: LiveMarketSnapshot,
        option_chain: dict[str, Any],
        *,
        kill_switch_active: bool,
    ) -> PaperEngineResult:
        now = _utc(snapshot.collected_at)
        current_date_et = as_eastern(now).date().isoformat()
        if trade.days_to_expiration == 0 and current_date_et > trade.trading_date_et:
            self._record_mark(trade, snapshot, phase="PRE_EXIT", option_bid=0.0, option_ask=0.0)
            closed = self.database.close_paper_trade(
                trade.id,
                closed_at=now,
                exit_underlying_price=snapshot.qqq_quote.price,
                exit_option_price=0.0,
                exit_reason="MISSED FORCED EXIT / EXPIRED — conservative zero-value close",
                exit_fee=0.0,
            )
            self._set_reentry_guard(closed)
            self._record_mark(closed, snapshot, phase="EXIT", option_bid=0.0, option_ask=0.0, exit_reason=closed.exit_reason or "Expired")
            return PaperEngineResult(now, "EXITED", closed.exit_reason or "Expired", closed_trade=closed)

        quote = find_option_quote(option_chain, trade.option_symbol, now=now, config=self.option_config)
        if quote is None or quote.bid is None:
            if kill_switch_active:
                self.database.record_paper_event(
                    now,
                    "KILL_EXIT_PENDING",
                    trade.id,
                    "Manual kill switch is active, but a fresh executable held-option bid is unavailable. The engine will keep retrying and will not fabricate an exit fill.",
                )
                return PaperEngineResult(
                    now,
                    "KILL EXIT PENDING",
                    "Manual kill switch is active. Waiting for a fresh executable bid to flatten the simulated position safely.",
                    position=trade,
                )

            trade, elapsed, stop_changed = self._enter_data_defense(
                trade,
                snapshot,
                now,
                reason="Fresh held-option bid unavailable",
                option_bid=None,
                option_ask=None,
                quote_at=None,
            )
            state = self._load_data_defense(trade.id)
            pending = bool(state.get("safety_exit_pending"))
            tightened = bool(state.get("tightened"))
            action = "SAFETY EXIT PENDING" if pending else ("DATA DEFENSE" if tightened else "DATA WATCH")
            protection = (
                f"The premium stop was tightened once to ${trade.current_stop_option_price:.2f}. "
                if tightened
                else f"The existing premium stop remains unchanged at ${trade.current_stop_option_price:.2f}. "
            )
            message = (
                f"Fresh executable bid for the held option has been unavailable for {elapsed:.1f}s. "
                + protection
                + ("A safety exit will execute as soon as a valid bid returns. " if pending else "The engine is still inside the grace/recovery window. ")
                + "The kill switch was not activated."
            )
            return PaperEngineResult(
                now,
                action,
                message,
                position=trade,
            )

        bid = float(quote.bid)
        if kill_switch_active:
            closed = self.database.close_paper_trade(
                trade.id,
                closed_at=now,
                exit_underlying_price=snapshot.qqq_quote.price,
                exit_option_price=bid,
                exit_reason="KILL SWITCH — simulated position flattened at current bid",
                exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
            )
            self._set_reentry_guard(closed)
            self._clear_data_defense(trade.id)
            self._record_mark(
                closed,
                snapshot,
                phase="EXIT",
                option_bid=bid,
                option_ask=quote.ask,
                exit_reason=closed.exit_reason or "Kill switch",
            )
            return PaperEngineResult(now, "EXITED", closed.exit_reason or "Kill switch", closed_trade=closed)

        if not snapshot.ready_for_analysis:
            failed = [check.name for check in snapshot.checks if check.critical and not check.passed]
            detail = ", ".join(failed[:3]) or "critical validation failure"
            trade, elapsed, stop_changed = self._enter_data_defense(
                trade,
                snapshot,
                now,
                reason=detail,
                option_bid=bid,
                option_ask=quote.ask,
                quote_at=quote.quote_timestamp,
            )
            state = self._load_data_defense(trade.id)
            tightened = bool(state.get("tightened"))
            if bid <= trade.current_stop_option_price:
                close_label = "DATA DEFENSE STOP" if tightened else "PREMIUM STOP DURING DATA WATCH"
                stop_label = "tightened stop" if tightened else "existing stop"
                closed = self.database.close_paper_trade(
                    trade.id,
                    closed_at=now,
                    exit_underlying_price=snapshot.qqq_quote.price,
                    exit_option_price=bid,
                    exit_reason=(
                        f"{close_label} — bid ${bid:.2f} <= {stop_label} "
                        f"${trade.current_stop_option_price:.2f} ({detail}); kill switch not activated"
                    ),
                    exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
                )
                self._set_reentry_guard(closed)
                self._clear_data_defense(trade.id)
                self._record_mark(
                    closed,
                    snapshot,
                    phase="EXIT",
                    option_bid=bid,
                    option_ask=quote.ask,
                    exit_reason=closed.exit_reason or "Data defense stop",
                )
                return PaperEngineResult(now, "EXITED", closed.exit_reason or "Data defense stop", closed_trade=closed)

            exit_after = max(1.0, float(self.simulation_config.get("data_degradation_exit_seconds", 12.0)))
            if bool(state.get("safety_exit_pending")) and bool(self.simulation_config.get("data_failure_exit_enabled", True)):
                closed = self.database.close_paper_trade(
                    trade.id,
                    closed_at=now,
                    exit_underlying_price=snapshot.qqq_quote.price,
                    exit_option_price=bid,
                    exit_reason=f"DATA SAFETY EXIT — persistent {detail} for {elapsed:.1f}s; kill switch not activated",
                    exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
                )
                self._set_reentry_guard(closed)
                self._clear_data_defense(trade.id)
                self._record_mark(
                    closed,
                    snapshot,
                    phase="EXIT",
                    option_bid=bid,
                    option_ask=quote.ask,
                    exit_reason=closed.exit_reason or "Persistent data failure",
                )
                return PaperEngineResult(now, "EXITED", closed.exit_reason or "Persistent data failure", closed_trade=closed)

            action = "DATA DEFENSE" if tightened else "DATA WATCH"
            stop_text = (
                f"stop tightened once to ${trade.current_stop_option_price:.2f}"
                if tightened
                else f"existing stop preserved at ${trade.current_stop_option_price:.2f}"
            )
            return PaperEngineResult(
                now,
                action,
                f"Critical data degradation for {elapsed:.1f}s ({detail}); {stop_text}; kill switch remains off.",
                position=trade,
            )

        data_state = self._load_data_defense(trade.id)
        if data_state and bool(data_state.get("safety_exit_pending")) and bool(self.simulation_config.get("data_failure_exit_enabled", True)):
            closed = self.database.close_paper_trade(
                trade.id,
                closed_at=now,
                exit_underlying_price=snapshot.qqq_quote.price,
                exit_option_price=bid,
                exit_reason="DATA SAFETY EXIT — valid bid returned after persistent data failure; kill switch not activated",
                exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
            )
            self._set_reentry_guard(closed)
            self._clear_data_defense(trade.id)
            self._record_mark(closed, snapshot, phase="EXIT", option_bid=bid, option_ask=quote.ask, exit_reason=closed.exit_reason)
            return PaperEngineResult(now, "EXITED", closed.exit_reason or "Persistent data failure", closed_trade=closed)

        if data_state and not self._recover_data_defense(trade.id, now):
            trade = self.database.update_open_paper_trade(
                trade.id, option_bid=bid, option_ask=quote.ask, quote_at=quote.quote_timestamp,
                current_stop=trade.current_stop_option_price, defense_level="DATA RECOVERY",
            )
            if bid <= trade.current_stop_option_price:
                closed = self.database.close_paper_trade(
                    trade.id, closed_at=now, exit_underlying_price=snapshot.qqq_quote.price,
                    exit_option_price=bid,
                    exit_reason=f"PREMIUM EMERGENCY STOP DURING DATA RECOVERY — bid ${bid:.2f} <= stop ${trade.current_stop_option_price:.2f}",
                    exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
                )
                self._set_reentry_guard(closed)
                self._clear_data_defense(trade.id)
                self._record_mark(closed, snapshot, phase="EXIT", option_bid=bid, option_ask=quote.ask, exit_reason=closed.exit_reason)
                return PaperEngineResult(now, "EXITED", closed.exit_reason or "Premium stop", closed_trade=closed)
            return PaperEngineResult(
                now, "DATA RECOVERY",
                f"Data has recovered once; waiting for another healthy observation before normal stop management. Stop remains ${trade.current_stop_option_price:.2f}.",
                position=trade,
            )
        history_payloads = [
            row for row in self.database.recent_market_snapshot_payloads(10)
            if _payload_time(row) < now
        ]
        defense = evaluate_trade_defense(
            trade, snapshot, history_payloads, config={**self.strategy_config, **self.simulation_config}, current_option_bid=bid
        )
        structure = self._structure_candidate(snapshot, trade.side)
        updated_structure = self._ratcheted_structure(trade, structure)
        structure_changed = updated_structure is not None and (
            trade.structure_reference_price != updated_structure[1]
            or trade.structure_confirmed_at != updated_structure[3]
        )
        if updated_structure is None:
            structure_kind = trade.structure_kind
            structure_reference = trade.structure_reference_price
            structure_exit = trade.structure_exit_price
            structure_at = trade.structure_confirmed_at
        else:
            structure_kind, structure_reference, structure_exit, structure_at = updated_structure

        next_stop, profit_lock_label = self._profit_lock_stop(trade, bid, now=now)
        defense_stop = defense_stop_price(trade, defense)
        if defense_stop > next_stop:
            next_stop = defense_stop
            profit_lock_label = f"Defense {defense.level} ({defense.score:.0f}/100)"
        stop_changed = next_stop > trade.current_stop_option_price + 0.004
        defense_changed = defense.level != trade.defense_level or abs(defense.score - trade.defense_score) >= 10.0
        trade = self.database.update_open_paper_trade(
            trade.id,
            option_bid=bid,
            option_ask=quote.ask,
            quote_at=quote.quote_timestamp,
            current_stop=next_stop,
            moved_to_breakeven=next_stop >= self._fee_adjusted_breakeven(trade),
            structure_kind=structure_kind,
            structure_reference_price=structure_reference,
            structure_exit_price=structure_exit,
            structure_confirmed_at=structure_at,
            defense_score=defense.score,
            defense_level=defense.level,
        )
        if structure_changed and structure_reference is not None and structure_exit is not None:
            self.database.record_paper_event(
                now,
                "STRUCTURE_RATCHET",
                trade.id,
                self._structure_message(trade.side, structure_reference, structure_exit),
            )
        if stop_changed:
            self.database.record_paper_event(
                now,
                "PROFIT_LOCK_RATCHET",
                trade.id,
                f"{profit_lock_label}; premium stop raised to ${trade.current_stop_option_price:.2f} after peak bid ${trade.highest_option_bid:.2f}",
            )
        if defense_changed:
            self.database.record_paper_event(
                now, "DEFENSE_UPDATE", trade.id,
                f"Defense {defense.level} {defense.score:.0f}/100 — {defense.action}",
                payload={"signals": list(defense.signals), "minimum_lock_r": defense.minimum_lock_r},
            )

        self._record_mark(trade, snapshot, phase="MANAGE", option_bid=bid, option_ask=quote.ask)
        exit_reason = self._exit_reason(trade, snapshot, bid, kill_switch_active, defense=defense)
        if exit_reason is not None:
            closed = self.database.close_paper_trade(
                trade.id,
                closed_at=now,
                exit_underlying_price=snapshot.qqq_quote.price,
                exit_option_price=bid,
                exit_reason=exit_reason,
                exit_fee=float(self.simulation_config.get("per_contract_fee_dollars", 0.65)) * trade.quantity,
            )
            self._set_reentry_guard(closed)
            self._clear_data_defense(trade.id)
            self._record_mark(closed, snapshot, phase="EXIT", option_bid=bid, option_ask=quote.ask, exit_reason=exit_reason)
            return PaperEngineResult(now, "EXITED", exit_reason, closed_trade=closed)

        structure_text = "structure pending"
        if trade.structure_exit_price is not None:
            structure_text = f"5m structure exit ${trade.structure_exit_price:.2f}"
        return PaperEngineResult(
            now,
            "MANAGING",
            f"Open {trade.side}: bid ${bid:.2f}, unrealized P&L ${trade.unrealized_pnl:.2f}; premium stop ${trade.current_stop_option_price:.2f}; defense {defense.level} {defense.score:.0f}/100; {structure_text}.",
            position=trade,
        )

    def _reentry_guard_enabled(self) -> bool:
        return bool(
            self.simulation_config.get(
                "same_direction_reentry_requires_reset",
                self.simulation_config.get("same_setup_reentry_requires_reset", True),
            )
        )

    def _set_reentry_guard(self, trade: PaperTrade) -> None:
        if not self._reentry_guard_enabled():
            self.database.set_state("paper_reentry_guard", "{}")
            return
        payload = {
            "side": trade.side,
            "setup_name": trade.setup_name,
            "regime_name": trade.regime_name,
            "closed_at": None if trade.closed_at is None else _utc(trade.closed_at).isoformat(),
            "reset_observed": False,
            "reset_at": None,
        }
        self.database.set_state("paper_reentry_guard", json.dumps(payload))

    def _load_reentry_guard(self) -> dict[str, Any]:
        raw = self.database.get_state("paper_reentry_guard", "{}")
        try:
            value = json.loads(raw)
        except Exception:
            return {}
        return value if isinstance(value, dict) else {}

    def _observe_reentry_reset(self, side: str | None, setup_name: str | None, now: datetime) -> None:
        if not self._reentry_guard_enabled():
            return
        guard = self._load_reentry_guard()
        if not guard or bool(guard.get("reset_observed")):
            return

        previous_side = guard.get("side")
        # A genuine reset is observed when the directional setup disappears
        # (HOLD/opposite side) or when the same directional thesis remains but
        # no tactical execution trigger is currently active (ARMED). Merely
        # renaming/switching the tactical setup is NOT a reset.
        direction_cleared = side is None or side != previous_side
        tactical_trigger_cleared = side == previous_side and setup_name is None
        if direction_cleared or tactical_trigger_cleared:
            guard["reset_observed"] = True
            guard["reset_at"] = now.isoformat()
            self.database.set_state("paper_reentry_guard", json.dumps(guard))
            reset_kind = "direction cleared" if direction_cleared else "tactical trigger cleared"
            self.database.record_paper_event(
                now, "REENTRY_RESET", None,
                f"{previous_side} re-entry reset observed ({reset_kind}); a future fresh tactical trigger may re-enter.",
                payload=guard,
            )

    def _reentry_blocker(self, side: str, setup_name: str) -> str | None:
        if not self._reentry_guard_enabled():
            return None
        guard = self._load_reentry_guard()
        if not guard or bool(guard.get("reset_observed")):
            return None
        if guard.get("side") == side:
            previous_setup = str(guard.get("setup_name") or "UNKNOWN")
            return (
                f"{side} re-entry has not reset since the previous exit "
                f"(previous setup {previous_setup}; current setup {setup_name})"
            )
        return None

    def _data_defense_key(self, trade_id: int) -> str:
        return f"paper_data_defense_{trade_id}"

    def _load_data_defense(self, trade_id: int) -> dict[str, Any]:
        raw = self.database.get_state(self._data_defense_key(trade_id), "")
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except Exception:
            return {}
        return value if isinstance(value, dict) else {}

    def _clear_data_defense(self, trade_id: int) -> None:
        self.database.set_state(self._data_defense_key(trade_id), "")

    def _recover_data_defense(self, trade_id: int, now: datetime) -> bool:
        """Require consecutive healthy observations before clearing degradation state."""
        state = self._load_data_defense(trade_id)
        if not state:
            return True
        good_count = int(state.get("good_count", 0)) + 1
        state["good_count"] = good_count
        state["last_good_at"] = now.isoformat()
        required = max(1, int(self.simulation_config.get("data_defense_recovery_observations_required", 2)))
        if good_count < required:
            self.database.set_state(self._data_defense_key(trade_id), json.dumps(state))
            return False
        started = _parse_iso_utc(state.get("started_at"))
        elapsed = 0.0 if started is None else max(0.0, (now - started).total_seconds())
        self.database.record_paper_event(
            now,
            "DATA_RECOVERED",
            trade_id,
            f"Critical data remained healthy for {good_count} consecutive observations after {elapsed:.1f}s. Normal management resumed.",
            payload={"elapsed_seconds": elapsed, "good_observations": good_count, "tightened": bool(state.get("tightened"))},
        )
        self._clear_data_defense(trade_id)
        return True

    def _enter_data_defense(
        self,
        trade: PaperTrade,
        snapshot: LiveMarketSnapshot,
        now: datetime,
        *,
        reason: str,
        option_bid: float | None,
        option_ask: float | None,
        quote_at: datetime | None,
    ) -> tuple[PaperTrade, float, bool]:
        """Track data degradation with grace, persistence and one-time tightening.

        Transient failures never change the premium stop. A defensive stop is
        calculated only after both the grace period and the required number of
        consecutive bad observations have been met, and it is never repeatedly
        ratcheted by the same degradation episode.
        """
        state = self._load_data_defense(trade.id)
        started = _parse_iso_utc(state.get("started_at")) if state else None
        first_event = started is None
        if started is None:
            started = now
            state = {
                "started_at": started.isoformat(),
                "baseline_stop": trade.current_stop_option_price,
                "bad_count": 0,
                "good_count": 0,
                "tightened": False,
                "safety_exit_pending": False,
            }
        elapsed = max(0.0, (now - started).total_seconds())
        state["last_seen_at"] = now.isoformat()
        state["reason"] = reason
        state["bad_count"] = int(state.get("bad_count", 0)) + 1
        state["good_count"] = 0

        grace = max(0.0, float(self.simulation_config.get("data_defense_grace_seconds", 8.0)))
        bad_required = max(1, int(self.simulation_config.get("data_defense_bad_observations_required", 3)))
        persistent = elapsed >= grace and int(state["bad_count"]) >= bad_required
        exit_after = max(grace, float(self.simulation_config.get("data_degradation_exit_seconds", 12.0)))
        # A controlled safety exit is needed only when the held contract itself
        # has no executable bid. If QQQ/context data is stale but the option bid
        # remains live, preserve premium-stop protection and wait for recovery.
        if persistent and elapsed >= exit_after and option_bid is None:
            state["safety_exit_pending"] = True

        last_reliable_bid = float(option_bid if option_bid is not None else trade.current_option_price)
        defensive_stop = trade.current_stop_option_price
        stop_changed = False
        if persistent and not bool(state.get("tightened")):
            risk = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
            buffer_r = max(0.05, float(self.simulation_config.get("data_defense_stop_buffer_r", 0.25)))
            candidate_stop = last_reliable_bid - max(0.01, risk * buffer_r)
            if last_reliable_bid > trade.entry_option_price:
                candidate_stop = max(candidate_stop, self._fee_adjusted_breakeven(trade))
            candidate_stop = max(trade.current_stop_option_price, candidate_stop)
            if option_bid is not None and candidate_stop >= option_bid:
                candidate_stop = max(trade.current_stop_option_price, option_bid - 0.01)
            defensive_stop = _round_cent(max(0.01, candidate_stop))
            stop_changed = defensive_stop > trade.current_stop_option_price + 0.004
            state["tightened"] = True
            state["tightened_at"] = now.isoformat()
            state["defensive_stop"] = defensive_stop

        level = "DATA DEFENSE" if bool(state.get("tightened")) else "DATA WATCH"
        updated = self.database.update_open_paper_trade(
            trade.id,
            option_bid=last_reliable_bid,
            option_ask=option_ask if option_ask is not None else trade.last_option_ask,
            quote_at=quote_at if quote_at is not None else trade.last_quote_at,
            current_stop=defensive_stop,
            moved_to_breakeven=defensive_stop >= self._fee_adjusted_breakeven(trade),
            defense_score=max(70.0 if level == "DATA DEFENSE" else 40.0, trade.defense_score),
            defense_level=level,
        )
        state["stop"] = updated.current_stop_option_price
        self.database.set_state(self._data_defense_key(trade.id), json.dumps(state))

        if first_event:
            self.database.record_paper_event(
                now,
                "DATA_DEGRADATION_DETECTED",
                trade.id,
                f"{reason}. Grace period started; the existing premium stop remains ${updated.current_stop_option_price:.2f}.",
                payload=state,
            )
        if persistent and bool(state.get("tightened")) and state.get("tightened_at") == now.isoformat():
            self.database.record_paper_event(
                now,
                "DATA_DEFENSE_ACTIVATED",
                trade.id,
                f"{reason} persisted for {elapsed:.1f}s across {state['bad_count']} observations. Premium stop tightened once to ${updated.current_stop_option_price:.2f}.",
                payload=state,
            )
        return updated, elapsed, stop_changed

    def _record_mark(
        self,
        trade: PaperTrade,
        snapshot: LiveMarketSnapshot,
        *,
        phase: str,
        option_bid: float | None,
        option_ask: float | None,
        exit_reason: str | None = None,
    ) -> None:
        marked_at = _utc(snapshot.collected_at)
        if phase == "MANAGE":
            minimum_ms = max(0, int(self.simulation_config.get("trade_mark_min_interval_ms", 1000)))
            previous = self._last_mark_at.get(trade.id)
            if previous is not None and (marked_at - previous).total_seconds() * 1000.0 < minimum_ms:
                return
        self._last_mark_at[trade.id] = marked_at
        self.database.record_trade_mark(
            trade.id,
            marked_at=marked_at,
            phase=phase,
            qqq_price=snapshot.qqq_quote.price,
            option_bid=None if option_bid is None else float(option_bid),
            option_ask=None if option_ask is None else float(option_ask),
            qqq_vwap_1m=snapshot.qqq_1m.vwap,
            qqq_ema9_1m=snapshot.qqq_1m.ema9,
            qqq_ema20_1m=snapshot.qqq_1m.ema20,
            structure_reference_price=trade.structure_reference_price,
            structure_exit_price=trade.structure_exit_price,
            premium_stop_price=trade.current_stop_option_price,
            payload={
                "market_session": snapshot.market_session,
                "structure_kind": trade.structure_kind,
                "exit_reason": exit_reason,
                "setup_name": trade.setup_name,
                "regime_name": trade.regime_name,
                "regime_confidence": trade.regime_confidence,
                "defense_score": trade.defense_score,
                "defense_level": trade.defense_level,
                "rsi_1m": snapshot.qqq_1m.rsi14,
                "rsi_2m": None if snapshot.qqq_2m is None else snapshot.qqq_2m.rsi14,
                "rsi_5m": snapshot.qqq_5m.rsi14,
                "ema9_2m": None if snapshot.qqq_2m is None else snapshot.qqq_2m.ema9,
                "ema20_2m": None if snapshot.qqq_2m is None else snapshot.qqq_2m.ema20,
                "ema9_5m": snapshot.qqq_5m.ema9,
                "ema20_5m": snapshot.qqq_5m.ema20,
            },
        )

    def _fee_adjusted_breakeven(self, trade: PaperTrade) -> float:
        fee = float(self.simulation_config.get("per_contract_fee_dollars", 0.65))
        round_trip_fee_per_share = (fee * 2.0) / (100.0 * max(1, trade.quantity))
        return _round_cent(trade.entry_option_price + round_trip_fee_per_share)

    def _profit_lock_stop(
        self, trade: PaperTrade, current_bid: float, *, now: datetime | None = None
    ) -> tuple[float, str]:
        if not bool(self.simulation_config.get("profit_lock_enabled", True)):
            return trade.current_stop_option_price, "Profit lock disabled"
        risk = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
        peak = max(trade.highest_option_bid, current_bid)
        progress_r = (peak - trade.entry_option_price) / risk
        stop = trade.current_stop_option_price
        label = f"Peak progress {progress_r:.2f}R"

        if bool(self.simulation_config.get("fast_profit_protection_enabled", True)):
            current_time = _utc(now or trade.last_quote_at or trade.opened_at)
            age_seconds = max(0.0, (current_time - _utc(trade.opened_at)).total_seconds())
            fast_window = max(1.0, float(self.simulation_config.get("fast_profit_window_seconds", 90)))
            fast_trigger = max(0.1, float(self.simulation_config.get("fast_profit_trigger_r", 0.50)))
            if age_seconds <= fast_window and progress_r + 1e-9 >= fast_trigger:
                fast_lock_r = float(self.simulation_config.get("fast_profit_lock_r", 0.0))
                fast_candidate = (
                    self._fee_adjusted_breakeven(trade)
                    if fast_lock_r <= 0
                    else _round_cent(trade.entry_option_price + fast_lock_r * risk)
                )
                if fast_candidate > stop:
                    stop = fast_candidate
                    label = (
                        f"Fast move {progress_r:.2f}R in {age_seconds:.0f}s; "
                        + ("locking fee-adjusted breakeven" if fast_lock_r <= 0 else f"locking {fast_lock_r:+.2f}R")
                    )

        default_ladder = [
            {"trigger_r": 1.0, "lock": "lock_r", "lock_r": 0.5, "enabled": True},
            {"trigger_r": 1.5, "lock": "lock_r", "lock_r": 1.0, "enabled": True},
            {"trigger_r": 2.0, "lock": "lock_r", "lock_r": 1.5, "enabled": True},
            {"trigger_r": 2.5, "lock": "lock_r", "lock_r": 2.0, "enabled": True},
            {"trigger_r": 3.0, "lock": "lock_r", "lock_r": 2.5, "enabled": True},
        ]
        ladder = self.simulation_config.get("profit_lock_ladder", default_ladder)
        if not isinstance(ladder, list) or not ladder:
            ladder = default_ladder
        reached: list[tuple[float, float, str]] = []
        for raw in ladder:
            if not isinstance(raw, dict) or not bool(raw.get("enabled", True)):
                continue
            try:
                trigger_r = float(raw.get("trigger_r"))
            except (TypeError, ValueError):
                continue
            if progress_r + 1e-9 < trigger_r:
                continue
            lock_mode = str(raw.get("lock", "lock_r"))
            if lock_mode == "fee_adjusted_breakeven":
                candidate = self._fee_adjusted_breakeven(trade)
                description = f"{trigger_r:g}R reached; locking fee-adjusted breakeven"
                lock_r = 0.0
            else:
                try:
                    lock_r = float(raw.get("lock_r", 0.0))
                except (TypeError, ValueError):
                    lock_r = 0.0
                candidate = _round_cent(trade.entry_option_price + lock_r * risk)
                description = f"{trigger_r:g}R reached; locking at least {lock_r:+g}R"
            reached.append((trigger_r, candidate, description))
        if reached:
            reached.sort(key=lambda item: item[0])
            _, candidate, description = max(reached, key=lambda item: item[1])
            if candidate >= stop:
                stop = candidate
                label = description
        return _round_cent(stop), label

    def _exit_reason(
        self,
        trade: PaperTrade,
        snapshot: LiveMarketSnapshot,
        bid: float,
        kill_switch_active: bool,
        defense=None,
    ) -> str | None:
        now = _utc(snapshot.collected_at)
        if kill_switch_active:
            return "KILL SWITCH — simulated position flattened at current bid"

        minutes_before_close = int(self.simulation_config.get("force_exit_minutes_before_close", 15))
        if snapshot.session_close is not None:
            force_time = _utc(snapshot.session_close) - timedelta(minutes=minutes_before_close)
            if now >= force_time:
                return f"FORCED SESSION EXIT — {minutes_before_close} minutes before close"

        if defense is not None and defense.exit_now:
            signals = ", ".join(defense.signals[:4])
            return f"DEFENSE EXIT — deterioration {defense.score:.0f}/100 ({signals})"

        if bid <= trade.current_stop_option_price:
            return f"PREMIUM EMERGENCY STOP — bid ${bid:.2f} <= stop ${trade.current_stop_option_price:.2f}"

        structure = snapshot.qqq_5m_structure
        if (
            bool(self.simulation_config.get("structure_exit_enabled", True))
            and trade.structure_exit_price is not None
            and structure is not None
            and structure.latest_completed_close is not None
        ):
            close = float(structure.latest_completed_close)
            if trade.side == "CALL" and close <= trade.structure_exit_price:
                return (
                    "5M STRUCTURE BREAK — completed candle close "
                    f"${close:.2f} <= higher-low exit ${trade.structure_exit_price:.2f}"
                )
            if trade.side == "PUT" and close >= trade.structure_exit_price:
                return (
                    "5M STRUCTURE BREAK — completed candle close "
                    f"${close:.2f} >= lower-high exit ${trade.structure_exit_price:.2f}"
                )

        stagnation_reason = None
        if bool(self.simulation_config.get("stagnation_exit_enabled", True)):
            stagnation_reason = self._stagnation_exit_reason(trade, snapshot, now)
        if stagnation_reason is not None:
            return stagnation_reason
        return None

    def _stagnation_exit_reason(
        self,
        trade: PaperTrade,
        snapshot: LiveMarketSnapshot,
        now: datetime,
    ) -> str | None:
        stagnation_minutes = int(self.simulation_config.get("stagnation_minutes", 30))
        held_minutes = (now - _utc(trade.opened_at)).total_seconds() / 60.0
        if held_minutes < stagnation_minutes:
            return None

        risk_per_share = max(0.01, trade.entry_option_price - trade.initial_stop_option_price)
        max_progress_r = (trade.highest_option_bid - trade.entry_option_price) / risk_per_share
        minimum_progress_r = float(self.simulation_config.get("stagnation_min_progress_r", 0.5))
        if max_progress_r >= minimum_progress_r:
            return None

        required_markets = int(self.strategy_config.get("minimum_aligned_markets", 3))
        if trade.side == "CALL":
            weakening = {
                "QQQ below 1m EMA9": snapshot.qqq_quote.price < snapshot.qqq_1m.ema9,
                "QQQ 5m close below EMA9": snapshot.qqq_5m.close < snapshot.qqq_5m.ema9,
                "SPY no longer bullish": not snapshot.spy_5m.bullish,
                "Bullish market alignment weakened": snapshot.bullish_market_count < required_markets,
            }
        else:
            weakening = {
                "QQQ above 1m EMA9": snapshot.qqq_quote.price > snapshot.qqq_1m.ema9,
                "QQQ 5m close above EMA9": snapshot.qqq_5m.close > snapshot.qqq_5m.ema9,
                "SPY no longer bearish": not snapshot.spy_5m.bearish,
                "Bearish market alignment weakened": snapshot.bearish_market_count < required_markets,
            }
        active = [name for name, passed in weakening.items() if passed]
        minimum_signals = int(self.simulation_config.get("stagnation_min_weakening_signals", 2))
        if len(active) < minimum_signals:
            return None
        return (
            f"STAGNATION EXIT — held {held_minutes:.0f}m, max progress {max_progress_r:.2f}R "
            f"(< {minimum_progress_r:.2f}R), weakening: {', '.join(active)}"
        )

    def _structure_candidate(
        self,
        snapshot: LiveMarketSnapshot,
        side: str,
    ) -> tuple[str, float, float, datetime] | None:
        if not bool(self.simulation_config.get("structure_exit_enabled", True)):
            return None
        structure = snapshot.qqq_5m_structure
        if structure is None:
            return None
        max_age_minutes = max(
            5.0, float(self.strategy_config.get("market_brain_structure_max_age_minutes", 30.0))
        )
        buffer_multiple = float(self.simulation_config.get("structure_buffer_atr_multiple", 0.10))
        buffer = max(0.0, snapshot.qqq_5m.atr14 * buffer_multiple)
        if side == "CALL":
            reference = structure.latest_higher_low
            confirmed_at = structure.latest_higher_low_at
            if reference is None or confirmed_at is None:
                return None
            if (_utc(snapshot.collected_at) - _utc(confirmed_at)).total_seconds() > max_age_minutes * 60.0:
                return None
            return "HIGHER_LOW", float(reference), _round_cent(float(reference) - buffer), confirmed_at
        reference = structure.latest_lower_high
        confirmed_at = structure.latest_lower_high_at
        if reference is None or confirmed_at is None:
            return None
        if (_utc(snapshot.collected_at) - _utc(confirmed_at)).total_seconds() > max_age_minutes * 60.0:
            return None
        return "LOWER_HIGH", float(reference), _round_cent(float(reference) + buffer), confirmed_at

    @staticmethod
    def _ratcheted_structure(
        trade: PaperTrade,
        candidate: tuple[str, float, float, datetime] | None,
    ) -> tuple[str, float, float, datetime] | None:
        if candidate is None:
            return None
        _, reference, _, confirmed_at = candidate
        if trade.structure_confirmed_at is not None and _utc(confirmed_at) <= _utc(trade.structure_confirmed_at):
            return None
        if trade.structure_reference_price is None:
            return candidate
        if trade.side == "CALL" and reference > trade.structure_reference_price:
            return candidate
        if trade.side == "PUT" and reference < trade.structure_reference_price:
            return candidate
        return None

    @staticmethod
    def _structure_message(side: str, reference: float, exit_price: float) -> str:
        if side == "CALL":
            return f"Higher low ${reference:.2f}; completed 5m close exit below ${exit_price:.2f}"
        return f"Lower high ${reference:.2f}; completed 5m close exit above ${exit_price:.2f}"


def _payload_time(value: dict[str, Any]) -> datetime:
    raw = value.get("collected_at") if isinstance(value, dict) else None
    try:
        return _utc(datetime.fromisoformat(str(raw)))
    except Exception:
        return datetime.min.replace(tzinfo=timezone.utc)


def _parse_iso_utc(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return _utc(datetime.fromisoformat(str(value)))
    except Exception:
        return None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _round_cent(value: float | Decimal) -> float:
    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    return float(decimal_value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
