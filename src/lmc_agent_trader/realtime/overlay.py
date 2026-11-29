from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from ..data.context_engine import build_market_context_v2
from ..data.indicators import calculate_indicators, calculate_market_structure, resample_candles
from ..market_clock import market_session_details
from ..models import DataQualityCheck, LiveMarketSnapshot, OptionCandidate, QuoteSnapshot
from .candles import LiveCandleBook
from .state import RealtimeStateStore


class LiveSnapshotAssembler:
    """Overlay streaming QQQ/option data onto the latest full REST context."""

    def __init__(self, *, data_config: dict[str, Any], option_config: dict[str, Any], realtime_config: dict[str, Any]):
        self.data_config = data_config
        self.option_config = option_config
        self.realtime_config = realtime_config

    def assemble(
        self,
        base_snapshot: LiveMarketSnapshot,
        base_frames: dict[str, Any],
        candle_book: LiveCandleBook,
        state: RealtimeStateStore,
    ) -> LiveMarketSnapshot:
        now = datetime.now(timezone.utc)
        state_snapshot = state.snapshot()
        equity = state_snapshot.get("equities", {}).get(base_snapshot.qqq_quote.symbol, {})
        frame_1m = candle_book.frame()
        if len(frame_1m) < 20:
            frame_1m = base_frames["1M"].copy()

        q1 = calculate_indicators("QQQ", 1, frame_1m)
        frame_2m = resample_candles(frame_1m, 2)
        frame_5m = resample_candles(frame_1m, 5)
        frame_15m = resample_candles(frame_1m, 15)
        q2 = calculate_indicators("QQQ", 2, frame_2m)
        q5 = calculate_indicators("QQQ", 5, frame_5m)
        q15 = calculate_indicators("QQQ", 15, frame_15m)

        pivot_left = int(self.data_config.get("structure_pivot_left_bars", 2))
        pivot_right = int(self.data_config.get("structure_pivot_right_bars", 2))
        s1 = calculate_market_structure("QQQ", 1, frame_1m, as_of=now, pivot_left_bars=pivot_left, pivot_right_bars=pivot_right)
        s2 = calculate_market_structure("QQQ", 2, frame_2m, as_of=now, pivot_left_bars=pivot_left, pivot_right_bars=pivot_right)
        s5 = calculate_market_structure("QQQ", 5, frame_5m, as_of=now, pivot_left_bars=pivot_left, pivot_right_bars=pivot_right)

        quote = _quote_from_stream(base_snapshot.qqq_quote, equity, now)
        call = _candidate_from_stream(base_snapshot.call_candidate, state_snapshot.get("options", {}))
        put = _candidate_from_stream(base_snapshot.put_candidate, state_snapshot.get("options", {}))

        frames = dict(base_frames)
        frames.update({"1M": frame_1m, "2M": frame_2m, "5M": frame_5m, "15M": frame_15m})
        indicators = dict(base_frames.get("INDICATORS", {}))
        indicators.update({"1M": q1, "2M": q2, "5M": q5, "15M": q15})
        context = base_snapshot.context_v2
        required = {"30M", "1H", "4H", "DAILY", "WEEKLY", "MONTHLY"}
        if required.issubset(frames) and required.issubset(indicators):
            context = build_market_context_v2(
                symbol="QQQ", as_of=now, price=quote.price, atr_reference=q5.atr14,
                frames={name: frames[name] for name in ("1M","2M","5M","15M","30M","1H","4H","DAILY","WEEKLY","MONTHLY")},
                indicators={name: indicators[name] for name in ("1M","2M","5M","15M","30M","1H","4H","DAILY","WEEKLY","MONTHLY")},
                regular_1m_frame=frame_1m,
                extended_1m_frame=frames.get("EXTENDED_1M", frame_1m),
                daily_frame=frames["DAILY"],
            )

        checks = _stream_checks(
            base_snapshot=base_snapshot,
            state_snapshot=state_snapshot,
            now=now,
            call=call,
            put=put,
            candle_count=len(frame_1m),
            realtime_config=self.realtime_config,
        )
        session = market_session_details(now)
        return replace(
            base_snapshot,
            collected_at=now,
            market_session=session.label,
            qqq_quote=quote,
            qqq_1m=q1,
            qqq_2m=q2,
            qqq_5m=q5,
            qqq_15m=q15,
            qqq_1m_structure=s1,
            qqq_2m_structure=s2,
            qqq_5m_structure=s5,
            call_candidate=call,
            put_candidate=put,
            checks=tuple(checks),
            context_v2=context,
            session_open=session.session_open,
            session_close=session.session_close,
            early_close=session.early_close,
        )


def patch_option_chain_quote(chain: dict[str, Any], symbol: str, quote: dict[str, Any]) -> dict[str, Any]:
    patched = deepcopy(chain)
    for map_name in ("callExpDateMap", "putExpDateMap"):
        for strikes in patched.get(map_name, {}).values():
            for items in (strikes or {}).values():
                for item in items or []:
                    if str(item.get("symbol", "")).strip() != str(symbol).strip():
                        continue
                    _apply_stream_quote(item, quote)
                    return patched

    # A recently closed option can fall outside the next REST chain window after
    # QQQ moves. The Streamer still has its live quote, so create a minimal OCC
    # contract row rather than discarding the 5/10/15-minute exit evidence.
    synthetic = _synthetic_occ_contract(symbol, quote)
    if synthetic is None:
        return patched
    map_name, expiration_key, strike_key, contract = synthetic
    patched.setdefault(map_name, {}).setdefault(expiration_key, {}).setdefault(strike_key, []).append(contract)
    return patched


def _apply_stream_quote(item: dict[str, Any], quote: dict[str, Any]) -> None:
    bid = _num(quote.get("bid"))
    ask = _num(quote.get("ask"))
    last = _num(quote.get("last"))
    mark = _num(quote.get("mark"))
    if mark is None and bid is not None and ask is not None:
        mark = (bid + ask) / 2.0
    if bid is not None:
        item["bid"] = bid
        item["bidPrice"] = bid
    if ask is not None:
        item["ask"] = ask
        item["askPrice"] = ask
    if last is not None:
        item["last"] = last
        item["lastPrice"] = last
    if mark is not None:
        item["mark"] = mark
        item["markPrice"] = mark
    timestamp_values = [quote.get("quote_time_ms"), quote.get("trade_time_ms"), quote.get("receipt_time_ms")]
    timestamp_numbers = [int(value) for value in timestamp_values if value is not None]
    if timestamp_numbers:
        # For Change-delivery, receipt time is authoritative for transport
        # freshness even when the exchange quote timestamp field did not change.
        item["quoteTimeInLong"] = max(timestamp_numbers)


def _synthetic_occ_contract(
    symbol: str, quote: dict[str, Any]
) -> tuple[str, str, str, dict[str, Any]] | None:
    raw = str(symbol).rstrip()
    if len(raw) < 16:
        return None
    tail = raw[-15:]
    date_text, option_type, strike_text = tail[:6], tail[6], tail[7:]
    if not date_text.isdigit() or option_type not in {"C", "P"} or not strike_text.isdigit():
        return None
    try:
        expiration = datetime.strptime(date_text, "%y%m%d").date()
        strike = int(strike_text) / 1000.0
    except (ValueError, OverflowError):
        return None
    side = "CALL" if option_type == "C" else "PUT"
    contract: dict[str, Any] = {
        "symbol": str(symbol).strip(),
        "description": str(symbol).strip(),
        "putCall": side,
        "strikePrice": strike,
        "daysToExpiration": max(0, (expiration - datetime.now(timezone.utc).date()).days),
    }
    _apply_stream_quote(contract, quote)
    expiration_key = f"{expiration.isoformat()}:0"
    strike_key = f"{strike:g}"
    return ("callExpDateMap" if side == "CALL" else "putExpDateMap", expiration_key, strike_key, contract)


def _quote_from_stream(base: QuoteSnapshot, item: dict[str, Any], now: datetime) -> QuoteSnapshot:
    price = _num(item.get("last")) or _num(item.get("mark")) or _num(item.get("bid")) or base.price
    ts_values = [item.get("quote_time_ms"), item.get("trade_time_ms"), item.get("receipt_time_ms")]
    ts_numbers = [int(value) for value in ts_values if value is not None]
    ts_ms = max(ts_numbers) if ts_numbers else None
    timestamp = datetime.fromtimestamp(int(ts_ms) / 1000, timezone.utc) if ts_ms else now
    return replace(
        base,
        price=float(price),
        bid=_num(item.get("bid")) if item else base.bid,
        ask=_num(item.get("ask")) if item else base.ask,
        timestamp=timestamp,
        day_high=_num(item.get("high")) or base.day_high,
        day_low=_num(item.get("low")) or base.day_low,
        open_price=_num(item.get("open")) or base.open_price,
        raw={"source": "schwab_streamer", **item},
    )


def _candidate_from_stream(candidate: OptionCandidate | None, options: dict[str, Any]) -> OptionCandidate | None:
    if candidate is None:
        return None
    item = options.get(candidate.symbol, {})
    if not item:
        return candidate
    bid = _num(item.get("bid"))
    ask = _num(item.get("ask"))
    mark = _num(item.get("mark"))
    if mark is None and bid is not None and ask is not None:
        mark = (bid + ask) / 2.0
    spread = None if bid is None or ask is None else max(0.0, ask - bid)
    spread_percent = None if spread is None or not mark else spread / mark * 100.0
    ts_values = [item.get("quote_time_ms"), item.get("trade_time_ms"), item.get("receipt_time_ms")]
    ts_numbers = [int(value) for value in ts_values if value is not None]
    ts_ms = max(ts_numbers) if ts_numbers else None
    ts = datetime.fromtimestamp(int(ts_ms) / 1000, timezone.utc) if ts_ms else candidate.quote_timestamp
    return replace(candidate, bid=bid or candidate.bid, ask=ask or candidate.ask, mark=mark or candidate.mark, spread=spread, spread_percent=spread_percent, quote_timestamp=ts)


def _stream_checks(*, base_snapshot: LiveMarketSnapshot, state_snapshot: dict[str, Any], now: datetime, call: OptionCandidate | None, put: OptionCandidate | None, candle_count: int, realtime_config: dict[str, Any]) -> list[DataQualityCheck]:
    engine = state_snapshot.get("engine", {})
    equity = state_snapshot.get("equities", {}).get("QQQ", {})
    max_quote_ms = int(realtime_config.get("max_equity_quote_age_ms", 2500))
    max_option_ms = int(realtime_config.get("max_option_quote_age_ms", 3500))
    quote_age = equity.get("age_ms")
    exchange_age = equity.get("exchange_age_ms")
    connected = engine.get("status") in {"LIVE", "MOCK"}
    delayed = bool(equity.get("delayed", False))
    status = str(equity.get("security_status", "Normal"))
    checks: list[DataQualityCheck] = [
        DataQualityCheck("Schwab Streamer connection", connected, f"status={engine.get('status', 'UNKNOWN')}", critical=True),
        DataQualityCheck("QQQ stream entitlement", not delayed, "delayed=false" if not delayed else "delayed=true", critical=True),
        DataQualityCheck(
            "QQQ stream freshness",
            quote_age is not None and quote_age <= max_quote_ms,
            (
                f"transport {quote_age}ms old; exchange {exchange_age}ms old; limit {max_quote_ms}ms"
                if quote_age is not None and exchange_age is not None
                else f"transport {quote_age}ms old; limit {max_quote_ms}ms"
                if quote_age is not None
                else "No streaming quote"
            ),
            critical=True,
        ),
        DataQualityCheck("QQQ security status", status.lower() == "normal", f"status={status}", critical=True),
        DataQualityCheck("Live candle depth", candle_count >= 20, f"{candle_count} one-minute candles", critical=True),
    ]
    for side, candidate in (("CALL", call), ("PUT", put)):
        if candidate is None:
            checks.append(DataQualityCheck(f"{side} contract available", False, "No selected contract", critical=False))
            continue
        item = state_snapshot.get("options", {}).get(candidate.symbol, {})
        age = item.get("age_ms")
        healthy = age is not None and age <= max_option_ms and not bool(item.get("delayed", False)) and str(item.get("security_status", "Normal")).lower() == "normal"
        checks.append(DataQualityCheck(f"{side} option stream", healthy, f"{age}ms old; limit {max_option_ms}ms" if age is not None else "Awaiting option stream", critical=False))
    ignored = {"QQQ quote freshness", "QQQ 1-minute candle freshness", "QQQ quote vs latest 1-minute close", "QQQ quote vs option-chain underlying"}
    checks.extend(check for check in base_snapshot.checks if check.name not in ignored)
    return checks


def _num(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None
