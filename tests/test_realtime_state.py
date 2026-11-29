from __future__ import annotations

import json
from pathlib import Path

from lmc_agent_trader.realtime.state import RealtimeStateStore


def test_change_delivery_merges_partial_quote_and_publishes(tmp_path: Path) -> None:
    output = tmp_path / "runtime" / "state.json"
    state = RealtimeStateStore(output)
    state.merge_quote("EQUITY", "QQQ", {"bid": 100.0, "ask": 100.02, "quote_time_ms": 1_000})
    state.merge_quote("EQUITY", "QQQ", {"last": 100.01, "trade_time_ms": 1_001})

    quote = state.snapshot()["equities"]["QQQ"]
    assert quote["bid"] == 100.0
    assert quote["ask"] == 100.02
    assert quote["last"] == 100.01
    assert output.exists()
    state.publish(force=True)
    saved = json.loads(output.read_text())
    assert saved["equities"]["QQQ"]["last"] == 100.01


def test_record_decision_updates_latency_and_count(tmp_path: Path) -> None:
    state = RealtimeStateStore(tmp_path / "state.json")
    state.record_decision(action="CALL", paper_action="ENTERED", latency_ms=12.345)
    engine = state.snapshot()["engine"]
    assert engine["last_action"] == "CALL"
    assert engine["last_paper_action"] == "ENTERED"
    assert engine["last_decision_latency_ms"] == 12.35
    assert engine["decision_count"] == 1


def test_stream_transport_freshness_uses_receipt_even_when_exchange_timestamp_is_old(tmp_path: Path) -> None:
    state = RealtimeStateStore(tmp_path / "state.json")
    state.merge_quote("EQUITY", "QQQ", {"bid": 100.0, "ask": 100.02, "quote_time_ms": 1_000})
    quote = state.snapshot()["equities"]["QQQ"]

    assert quote["age_ms"] < 1_000
    assert quote["exchange_age_ms"] > 1_000_000
