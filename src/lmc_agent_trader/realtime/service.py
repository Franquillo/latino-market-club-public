from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any

from ..data.options import diagnose_option_selection, select_option_candidate
from ..research import record_research_cycle
from ..strategy import evaluate_shadow_snapshot
from .candles import LiveCandleBook
from .overlay import LiveSnapshotAssembler, patch_option_chain_quote
from .state import RealtimeStateStore

LOG = logging.getLogger(__name__)


class RealtimeTradingService:
    """Persistent event-driven Schwab Streamer paper-trading service.

    Slow REST context and contract discovery run on a controlled cadence. QQQ,
    chart, and selected-option events update local state immediately and wake a
    debounced decision worker. No broker order method is called.
    """

    def __init__(
        self,
        *,
        broker: Any,
        data_engine: Any,
        database: Any,
        paper_engine: Any,
        shadow_engine: Any | None = None,
        risk_config: dict[str, Any],
        strategy_config: dict[str, Any],
        option_config: dict[str, Any],
        gex_config: dict[str, Any],
        simulation_config: dict[str, Any],
        data_config: dict[str, Any],
        realtime_config: dict[str, Any],
        state_store: RealtimeStateStore,
    ):
        self.broker = broker
        self.data_engine = data_engine
        self.database = database
        self.paper_engine = paper_engine
        self.shadow_engine = shadow_engine
        self.risk_config = risk_config
        self.strategy_config = strategy_config
        self.option_config = option_config
        self.gex_config = gex_config
        self.simulation_config = simulation_config
        self.data_config = data_config
        self.realtime_config = realtime_config
        self.state = state_store
        self.primary_symbol = str(data_config.get("primary_symbol", "QQQ")).upper()
        self.candles = LiveCandleBook(self.primary_symbol, max_bars=int(realtime_config.get("max_live_candles", 2500)))
        self.assembler = LiveSnapshotAssembler(data_config=data_config, option_config=option_config, realtime_config=realtime_config)
        self._stop = asyncio.Event()
        self._decision_event = asyncio.Event()
        self._base_snapshot = None
        self._base_frames: dict[str, Any] = {}
        self._option_chain: dict[str, Any] = {}
        self._stream = None
        self._subscribed_options: set[str] = set()
        self._last_eval_monotonic = 0.0
        self._last_journal_monotonic = 0.0
        self._last_decision_signature: tuple[Any, ...] | None = None

    async def run_forever(self) -> None:
        backoff = 1.0
        self.state.update_engine(status="STARTING", last_error=None)
        while not self._stop.is_set():
            try:
                if self.broker.__class__.__name__ == "MockBroker":
                    await self._run_mock()
                    return
                await self._run_schwab_connection()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.exception("Realtime connection failed")
                self._stream = None
                self._subscribed_options.clear()
                self.state.update_engine(status="ERROR", last_error=f"{type(exc).__name__}: {exc}")
                if self._stop.is_set():
                    break
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)
                engine = self.state.snapshot()["engine"]
                self.state.update_engine(reconnect_count=int(engine.get("reconnect_count", 0)) + 1, status="RECONNECTING")
        self.state.update_engine(status="STOPPED")

    async def stop(self) -> None:
        self._stop.set()
        self._decision_event.set()
        if self._stream is not None:
            try:
                await self._stream.logout()
            except Exception:
                pass

    async def _run_schwab_connection(self) -> None:
        # macOS Python.org builds commonly use certifi instead of the system
        # Keychain. If a locally trusted root is present in Keychain (for
        # example from a network security product), secure WebSockets can fail
        # with CERTIFICATE_VERIFY_FAILED even though HTTPS REST calls work.
        # truststore makes Python use the native macOS trust store without
        # disabling certificate verification.
        try:
            import truststore

            truststore.inject_into_ssl()
        except Exception as exc:
            LOG.warning("Could not enable native macOS certificate trust: %s", exc)

        from schwab.streaming import StreamClient

        await self._refresh_full_context()
        client = self.broker.get_raw_client()
        stream = StreamClient(client, enforce_enums=True)
        self._stream = stream
        self._subscribed_options.clear()
        stream.add_level_one_equity_handler(self._on_equity)
        stream.add_level_one_option_handler(self._on_option)
        stream.add_chart_equity_handler(self._on_chart)

        self.state.update_engine(status="CONNECTING", last_error=None)
        await stream.login(websocket_connect_args={"ping_interval": 20, "ping_timeout": 20, "close_timeout": 5})
        await stream.level_one_equity_subs([self.primary_symbol], fields=_equity_fields(stream))
        await stream.chart_equity_subs([self.primary_symbol])
        await self._sync_option_subscriptions()
        self.state.update_engine(status="LIVE", connected_at=datetime.now(timezone.utc).isoformat(), last_error=None)

        tasks = [
            asyncio.create_task(self._message_pump(), name="stream-message-pump"),
            asyncio.create_task(self._context_refresh_loop(), name="context-refresh"),
            asyncio.create_task(self._decision_loop(), name="decision-loop"),
            asyncio.create_task(self._health_loop(), name="health-loop"),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc:
                raise exc
        if not self._stop.is_set():
            raise RuntimeError("Realtime tasks ended unexpectedly")

    async def _message_pump(self) -> None:
        assert self._stream is not None
        while not self._stop.is_set():
            await self._stream.handle_message()
            self.state.mark_stream_message()

    async def _context_refresh_loop(self) -> None:
        interval = max(30.0, float(self.realtime_config.get("context_refresh_seconds", 60)))
        while not self._stop.is_set():
            await asyncio.sleep(interval)
            await self._refresh_full_context()
            await self._sync_option_subscriptions()

    async def _health_loop(self) -> None:
        stale_seconds = max(2.0, float(self.realtime_config.get("stream_stale_seconds", 8.0)))
        while not self._stop.is_set():
            await asyncio.sleep(1.0)
            snap = self.state.snapshot()
            last = snap.get("engine", {}).get("last_stream_message_at")
            if not last:
                continue
            try:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
            except Exception:
                continue
            if age > stale_seconds:
                self.state.update_engine(status="STALE", last_error=f"No Streamer message for {age:.1f}s")
                self.state.set_health(False, [f"Streamer stale for {age:.1f}s"])
            elif snap.get("engine", {}).get("status") == "STALE":
                self.state.update_engine(status="LIVE", last_error=None)

    async def _decision_loop(self) -> None:
        debounce = max(0.10, float(self.realtime_config.get("decision_debounce_ms", 350)) / 1000.0)
        while not self._stop.is_set():
            await self._decision_event.wait()
            self._decision_event.clear()
            elapsed = time.monotonic() - self._last_eval_monotonic
            if elapsed < debounce:
                await asyncio.sleep(debounce - elapsed)
            if self._stop.is_set() or self._base_snapshot is None or not self._base_frames:
                continue
            started = time.perf_counter()
            try:
                snapshot = self.assembler.assemble(self._base_snapshot, self._base_frames, self.candles, self.state)
                blockers = [check.name for check in snapshot.checks if check.critical and not check.passed]
                self.state.set_health(snapshot.ready_for_analysis, blockers)
                kill = self.database.get_state("kill_switch", "false").lower() == "true"
                enabled = self.database.get_state("paper_automation", "true").lower() == "true"
                try:
                    brain_state = json.loads(self.database.get_state("market_structure_brain", "{}"))
                except Exception:
                    brain_state = {}
                decision = evaluate_shadow_snapshot(
                    snapshot, self.risk_config, self.strategy_config,
                    kill_switch_active=kill, gex_config=self.gex_config,
                    brain_state=brain_state if isinstance(brain_state, dict) else {},
                )
                if decision.market_brain_state:
                    self.database.set_state("market_structure_brain", json.dumps(decision.market_brain_state, default=str))

                chain = self._live_option_chain()
                result = self.paper_engine.process(snapshot, decision, chain, kill_switch_active=kill, enabled=enabled)
                shadow_result = None
                if self.shadow_engine is not None:
                    shadow_enabled = bool(self.simulation_config.get("shadow_execution_enabled", True))
                    shadow_result = self.shadow_engine.process(snapshot, decision, chain, enabled=shadow_enabled)
                    self.database.set_state(
                        "shadow_last_summary",
                        json.dumps({
                            "action": shadow_result.action,
                            "opened_ids": list(shadow_result.opened_ids),
                            "closed_ids": list(shadow_result.closed_ids),
                            "managing_count": shadow_result.managing_count,
                            "rejected_count": shadow_result.rejected_count,
                            "timestamp": shadow_result.timestamp.isoformat(),
                        }),
                    )
                latency_ms = (time.perf_counter() - started) * 1000.0
                self.state.record_decision(action=decision.action, paper_action=result.action, latency_ms=latency_ms)
                self._last_eval_monotonic = time.monotonic()

                signature = (
                    decision.action, decision.market_phase, decision.selected_contract,
                    result.action, tuple(result.blockers),
                    None if shadow_result is None else shadow_result.action,
                    () if shadow_result is None else shadow_result.opened_ids,
                    () if shadow_result is None else shadow_result.closed_ids,
                )
                journal_interval = max(0.5, float(self.realtime_config.get("journal_interval_ms", 2000)) / 1000.0)
                should_journal = signature != self._last_decision_signature or time.monotonic() - self._last_journal_monotonic >= journal_interval
                if should_journal:
                    self.database.record_market_snapshot(snapshot)
                    self.database.record_agent_decision(decision)
                    self.database.record_agent_signal(decision, snapshot)
                    try:
                        record_research_cycle(
                            self.database, snapshot, decision, result,
                            shadow_result=shadow_result,
                            strategy_config=self.strategy_config,
                            simulation_config=self.simulation_config,
                            config_bundle={
                                "risk": self.risk_config, "strategy": self.strategy_config,
                                "simulation": self.simulation_config, "options": self.option_config,
                                "gex": self.gex_config, "data": self.data_config,
                                "realtime": self.realtime_config,
                            },
                        )
                    except Exception:
                        LOG.exception("Research recorder failed")
                    self._last_journal_monotonic = time.monotonic()
                    self._last_decision_signature = signature
            except Exception as exc:
                LOG.exception("Realtime decision failed")
                self.state.update_engine(last_error=f"Decision error: {type(exc).__name__}: {exc}")

    async def _refresh_full_context(self) -> None:
        if self._stream is None:
            self.state.update_engine(status="BOOTSTRAPPING", context_refreshing=True)
        else:
            self.state.update_engine(context_refreshing=True)
        refresh_started = time.perf_counter()
        snapshot = await asyncio.to_thread(self.data_engine.collect)
        refresh_duration_ms = (time.perf_counter() - refresh_started) * 1000.0
        self._base_snapshot = snapshot
        self._base_frames = dict(getattr(self.data_engine, "last_frames", {}))
        self._option_chain = deepcopy_dict(self.data_engine.last_option_chain)
        one_minute = self._base_frames.get("1M")
        if one_minute is not None:
            self.candles.seed(one_minute)
            self.state.set_candles(self.primary_symbol, self.candles.json_items(), sequence=self.candles.last_sequence)
        self.state.set_context_refresh(
            int(snapshot.collected_at.timestamp() * 1000),
            duration_ms=refresh_duration_ms,
        )
        call_symbol = snapshot.call_candidate.symbol if snapshot.call_candidate else None
        put_symbol = snapshot.put_candidate.symbol if snapshot.put_candidate else None
        call_reasons = () if call_symbol else diagnose_option_selection(
            self._option_chain,
            "CALL",
            self.option_config,
            now=snapshot.collected_at,
            underlying_price=snapshot.qqq_quote.price,
        )
        put_reasons = () if put_symbol else diagnose_option_selection(
            self._option_chain,
            "PUT",
            self.option_config,
            now=snapshot.collected_at,
            underlying_price=snapshot.qqq_quote.price,
        )
        self.state.set_contracts(
            call_symbol,
            put_symbol,
            call_reasons=call_reasons,
            put_reasons=put_reasons,
        )
        if self._stream is not None:
            self.state.update_engine(status="LIVE", context_refreshing=False)
        else:
            self.state.update_engine(context_refreshing=False)
        self._decision_event.set()

    async def _sync_option_subscriptions(self) -> None:
        if self._stream is None or self._base_snapshot is None:
            return
        desired = {
            candidate.symbol
            for candidate in (self._base_snapshot.call_candidate, self._base_snapshot.put_candidate)
            if candidate is not None
        }
        desired.update(self.database.open_shadow_symbols())
        managed = self.database.get_open_paper_trade()
        if managed is not None:
            desired.add(managed.option_symbol)
        if bool(self.simulation_config.get("post_exit_quote_capture_enabled", True)):
            raw_horizons = self.simulation_config.get("post_exit_quote_horizons_minutes", [5, 10, 15])
            try:
                horizons = sorted({int(value) for value in raw_horizons if int(value) > 0})
            except Exception:
                horizons = [5, 10, 15]
            tolerance = max(
                0.0,
                float(self.simulation_config.get("post_exit_quote_capture_tolerance_seconds", 90)),
            )
            desired.update(
                self.database.post_exit_option_symbols_to_monitor(
                    now=datetime.now(timezone.utc),
                    horizons_minutes=horizons,
                    tolerance_seconds=tolerance,
                )
            )
        remove = self._subscribed_options - desired
        add = desired - self._subscribed_options
        if remove:
            await self._stream.level_one_option_unsubs(sorted(remove))
        if add:
            if not self._subscribed_options:
                await self._stream.level_one_option_subs(sorted(add), fields=_option_fields(self._stream))
            else:
                await self._stream.level_one_option_add(sorted(add), fields=_option_fields(self._stream))
        self._subscribed_options = desired

    def _on_equity(self, message: dict[str, Any]) -> None:
        for item in message.get("content", []):
            symbol = str(item.get("key") or item.get("SYMBOL") or item.get("0") or "").strip()
            if not symbol:
                continue
            values = {
                "bid": _num(item.get("BID_PRICE") or item.get("1")),
                "ask": _num(item.get("ASK_PRICE") or item.get("2")),
                "last": _num(item.get("LAST_PRICE") or item.get("3")),
                "bid_size": _num(item.get("BID_SIZE") or item.get("4")),
                "ask_size": _num(item.get("ASK_SIZE") or item.get("5")),
                "total_volume": _num(item.get("TOTAL_VOLUME") or item.get("8")),
                "high": _num(item.get("HIGH_PRICE") or item.get("10")),
                "low": _num(item.get("LOW_PRICE") or item.get("11")),
                "open": _num(item.get("OPEN_PRICE") or item.get("17")),
                "mark": _num(item.get("MARK") or item.get("33")),
                "quote_time_ms": _int(item.get("QUOTE_TIME_MILLIS") or item.get("34")),
                "trade_time_ms": _int(item.get("TRADE_TIME_MILLIS") or item.get("35")),
                "bid_time_ms": _int(item.get("BID_TIME_MILLIS") or item.get("37")),
                "ask_time_ms": _int(item.get("ASK_TIME_MILLIS") or item.get("38")),
                "security_status": item.get("SECURITY_STATUS") or item.get("32") or "Normal",
                "delayed": bool(item.get("delayed", False)),
            }
            self.state.merge_quote("EQUITY", symbol, values)
            if symbol == self.primary_symbol:
                price = values["last"] or values["mark"] or values["bid"] or values["ask"]
                timestamp = values["trade_time_ms"] or values["quote_time_ms"] or int(time.time() * 1000)
                if price is not None:
                    self.candles.apply_tick(price, timestamp, values["total_volume"])
                    self.state.set_candles(symbol, self.candles.json_items(), sequence=self.candles.last_sequence)
                self._decision_event.set()

    def _on_option(self, message: dict[str, Any]) -> None:
        for item in message.get("content", []):
            symbol = str(item.get("key") or item.get("SYMBOL") or item.get("0") or "").strip()
            if not symbol:
                continue
            values = {
                "bid": _num(item.get("BID_PRICE") or item.get("2")),
                "ask": _num(item.get("ASK_PRICE") or item.get("3")),
                "last": _num(item.get("LAST_PRICE") or item.get("4")),
                "bid_size": _num(item.get("BID_SIZE") or item.get("16")),
                "ask_size": _num(item.get("ASK_SIZE") or item.get("17")),
                "total_volume": _num(item.get("TOTAL_VOLUME") or item.get("8")),
                "open_interest": _num(item.get("OPEN_INTEREST") or item.get("9")),
                "volatility": _num(item.get("VOLATILITY") or item.get("10")),
                "delta": _num(item.get("DELTA") or item.get("28")),
                "gamma": _num(item.get("GAMMA") or item.get("29")),
                "theta": _num(item.get("THETA") or item.get("30")),
                "vega": _num(item.get("VEGA") or item.get("31")),
                "mark": _num(item.get("MARK") or item.get("37")),
                "underlying_price": _num(item.get("UNDERLYING_PRICE") or item.get("35")),
                "quote_time_ms": _int(item.get("QUOTE_TIME_MILLIS") or item.get("38")),
                "trade_time_ms": _int(item.get("TRADE_TIME_MILLIS") or item.get("39")),
                "security_status": item.get("SECURITY_STATUS") or item.get("33") or "Normal",
                "delayed": bool(item.get("delayed", False)),
            }
            self.state.merge_quote("OPTION", symbol, values)
            self._decision_event.set()

    def _on_chart(self, message: dict[str, Any]) -> None:
        for item in message.get("content", []):
            symbol = str(item.get("key") or item.get("SYMBOL") or item.get("0") or self.primary_symbol).strip()
            if symbol != self.primary_symbol:
                continue
            self.candles.apply_chart_message(item)
            self.state.set_candles(symbol, self.candles.json_items(), sequence=self.candles.last_sequence)
            self._decision_event.set()

    def _live_option_chain(self) -> dict[str, Any]:
        chain = deepcopy_dict(self._option_chain)
        options = self.state.snapshot().get("options", {})
        for symbol, quote in options.items():
            chain = patch_option_chain_quote(chain, symbol, quote)
        return chain

    async def _run_mock(self) -> None:
        await self._refresh_full_context()
        self.state.update_engine(status="MOCK", connected_at=datetime.now(timezone.utc).isoformat(), provider="mock")
        decision_task = asyncio.create_task(self._decision_loop(), name="mock-decision")
        q = self._base_snapshot.qqq_quote.price
        step = 0
        while not self._stop.is_set():
            step += 1
            price = q + math.sin(step / 12.0) * 0.25 + step * 0.002
            now_ms = int(time.time() * 1000)
            self.state.merge_quote("EQUITY", self.primary_symbol, {"bid": price - .01, "ask": price + .01, "last": price, "mark": price, "quote_time_ms": now_ms, "trade_time_ms": now_ms, "security_status": "Normal", "delayed": False})
            self.candles.apply_tick(price, now_ms)
            self.state.set_candles(self.primary_symbol, self.candles.json_items(), sequence=self.candles.last_sequence)
            for candidate, sign in ((self._base_snapshot.call_candidate, 1), (self._base_snapshot.put_candidate, -1)):
                if candidate:
                    base_mark = candidate.mark or candidate.ask or 2.0
                    mark = max(.05, base_mark + sign * (price - q) * .45)
                    self.state.merge_quote("OPTION", candidate.symbol, {"bid": max(.01, mark-.04), "ask": mark+.04, "last": mark, "mark": mark, "quote_time_ms": now_ms, "trade_time_ms": now_ms, "security_status": "Normal", "delayed": False})
            self._decision_event.set()
            await asyncio.sleep(0.25)
        decision_task.cancel()


def _equity_fields(stream: Any) -> list[Any]:
    f = stream.LevelOneEquityFields
    names = ["SYMBOL","BID_PRICE","ASK_PRICE","LAST_PRICE","BID_SIZE","ASK_SIZE","TOTAL_VOLUME","HIGH_PRICE","LOW_PRICE","CLOSE_PRICE","OPEN_PRICE","REGULAR_MARKET_QUOTE","REGULAR_MARKET_TRADE","REGULAR_MARKET_LAST_PRICE","SECURITY_STATUS","MARK","QUOTE_TIME_MILLIS","TRADE_TIME_MILLIS","BID_TIME_MILLIS","ASK_TIME_MILLIS","NET_CHANGE_PERCENT","REGULAR_MARKET_CHANGE_PERCENT"]
    return [getattr(f, name) for name in names if hasattr(f, name)]


def _option_fields(stream: Any) -> list[Any]:
    f = stream.LevelOneOptionFields
    names = ["SYMBOL","BID_PRICE","ASK_PRICE","LAST_PRICE","TOTAL_VOLUME","OPEN_INTEREST","VOLATILITY","BID_SIZE","ASK_SIZE","LAST_SIZE","STRIKE_TYPE","CONTRACT_TYPE","UNDERLYING","DAYS_TO_EXPIRATION","DELTA","GAMMA","THETA","VEGA","RHO","SECURITY_STATUS","THEORETICAL_OPTION_VALUE","UNDERLYING_PRICE","MARK","QUOTE_TIME_MILLIS","TRADE_TIME_MILLIS","MARK_CHANGE","MARK_CHANGE_PERCENT","IS_PENNY","OPTION_ROOT"]
    return [getattr(f, name) for name in names if hasattr(f, name)]


def _num(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _int(value: Any) -> int | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed is None or not math.isfinite(parsed):
        return None
    return int(parsed)


def deepcopy_dict(value: dict[str, Any]) -> dict[str, Any]:
    import copy
    return copy.deepcopy(value)
