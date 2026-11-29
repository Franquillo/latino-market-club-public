from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from lmc_agent_trader.broker.schwab import _optional_number
from lmc_agent_trader.data.gex import _number as gex_number
from lmc_agent_trader.data.options import find_option_quote, select_option_candidate
from lmc_agent_trader.enums import InstrumentType, OrderType, TradingMode
from lmc_agent_trader.models import RiskState, TradeIntent
from lmc_agent_trader.realtime.candles import _float as candle_float
from lmc_agent_trader.realtime.overlay import _num as overlay_number
from lmc_agent_trader.realtime.service import _num as stream_number
from lmc_agent_trader.risk.governor import RiskGovernor

from test_paper_engine import OPTIONS, decision, engine, option_chain, snapshot

ET = ZoneInfo("America/New_York")
NONFINITE = (float("nan"), float("inf"), float("-inf"))


def _now() -> datetime:
    return datetime(2026, 8, 7, 10, 0, tzinfo=ET).astimezone(timezone.utc)


def _risk_config() -> dict:
    import json
    return json.loads(Path("config/risk.json").read_text())


def _intent(now: datetime, **overrides) -> TradeIntent:
    values = dict(
        symbol="QQQ",
        instrument=InstrumentType.LONG_CALL,
        quantity=1,
        order_type=OrderType.LIMIT,
        entry_price=2.00,
        stop_price=1.50,
        target_price=2.00,
        quote_timestamp=now,
        option_bid=2.00,
        option_ask=2.05,
    )
    values.update(overrides)
    return TradeIntent(**values)


@pytest.mark.parametrize("field", ["entry_price", "stop_price", "target_price", "option_bid", "option_ask"])
@pytest.mark.parametrize("bad", NONFINITE)
def test_risk_governor_rejects_nonfinite_market_numbers(field: str, bad: float):
    now = datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc)
    result = RiskGovernor(_risk_config(), TradingMode.SIMULATED).evaluate(
        _intent(now, **{field: bad}), RiskState(), now=now
    )
    assert result.approved is False
    assert any("invalid" in reason.lower() or "finite" in reason.lower() for reason in result.reasons)


def test_risk_governor_rejects_crossed_or_nonpositive_option_quote():
    now = datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc)
    governor = RiskGovernor(_risk_config(), TradingMode.SIMULATED)
    crossed = governor.evaluate(_intent(now, option_bid=2.10, option_ask=2.05), RiskState(), now=now)
    zero_bid = governor.evaluate(_intent(now, option_bid=0.0), RiskState(), now=now)
    assert not crossed.approved and "Option quote is crossed" in crossed.reasons
    assert not zero_bid.approved


def test_risk_governor_rejects_stop_at_or_above_entry():
    now = datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc)
    result = RiskGovernor(_risk_config(), TradingMode.SIMULATED).evaluate(
        _intent(now, stop_price=2.00), RiskState(), now=now
    )
    assert not result.approved
    assert any("stop price" in reason.lower() for reason in result.reasons)


@pytest.mark.parametrize("field", ["bid", "ask", "delta", "strikePrice", "daysToExpiration"])
@pytest.mark.parametrize("bad", NONFINITE)
def test_option_selector_rejects_nonfinite_contract_fields(field: str, bad: float):
    now = _now()
    ts = int(now.timestamp() * 1000)
    contract = {
        "symbol": "C711",
        "strikePrice": 711,
        "daysToExpiration": 0,
        "delta": 0.50,
        "bid": 2.00,
        "ask": 2.05,
        "mark": 2.025,
        "totalVolume": 5000,
        "openInterest": 5000,
        "quoteTimeInLong": ts,
    }
    contract[field] = bad
    chain = {
        "underlyingPrice": 711.0,
        "callExpDateMap": {"2026-08-07:0": {"711.0": [contract]}},
    }
    assert select_option_candidate(chain, "CALL", OPTIONS, now=now, underlying_price=711.0) is None


def test_nonfinite_mark_falls_back_to_finite_bid_ask_midpoint():
    now = _now()
    ts = int(now.timestamp() * 1000)
    contract = {
        "symbol": "C711", "strikePrice": 711, "daysToExpiration": 0, "delta": 0.50,
        "bid": 2.00, "ask": 2.05, "mark": float("nan"), "totalVolume": 5000,
        "openInterest": 5000, "quoteTimeInLong": ts,
    }
    chain = {"underlyingPrice": 711.0, "callExpDateMap": {"2026-08-07:0": {"711.0": [contract]}}}
    candidate = select_option_candidate(chain, "CALL", OPTIONS, now=now, underlying_price=711.0)
    assert candidate is not None
    assert candidate.mark == pytest.approx(2.025)
    assert math.isfinite(candidate.score)


@pytest.mark.parametrize(
    "chain",
    [
        None,
        [],
        {"underlyingPrice": 711.0, "callExpDateMap": []},
        {"underlyingPrice": 711.0, "callExpDateMap": {"x": []}},
        {"underlyingPrice": 711.0, "callExpDateMap": {"x": {"711": {}}}},
        {"underlyingPrice": 711.0, "callExpDateMap": {"x": {"711": [None, 1, "bad", {}]}}},
    ],
)
def test_malformed_option_chain_is_fail_closed(chain):
    now = _now()
    assert select_option_candidate(chain, "CALL", OPTIONS, now=now) is None
    assert find_option_quote(chain, "C711", now=now, config=OPTIONS) is None


@pytest.mark.parametrize("parser", [_optional_number, gex_number, stream_number, overlay_number, candle_float])
@pytest.mark.parametrize("bad", NONFINITE)
def test_market_data_ingestion_parsers_drop_nonfinite_values(parser, bad):
    assert parser(bad) is None


def test_transient_data_flapping_preserves_the_existing_stop(tmp_path):
    db, bot = engine(tmp_path)
    now = _now()
    first = option_chain(now)
    assert bot.process(snapshot(now, first), decision(now), first, kill_switch_active=False).action == "ENTERED"
    baseline = db.get_open_paper_trade().current_stop_option_price
    for seconds in (1, 2, 4, 7):
        stamp = now + timedelta(seconds=seconds)
        chain = option_chain(stamp, bid=2.00, ask=2.05)
        result = bot.process(snapshot(stamp, chain, data_ready=False), decision(stamp), chain, kill_switch_active=False)
        assert result.action == "DATA WATCH"
        assert db.get_open_paper_trade().current_stop_option_price == baseline


def test_context_failure_with_live_held_bid_never_forces_data_exit(tmp_path):
    db, bot = engine(tmp_path)
    now = _now()
    first = option_chain(now)
    bot.process(snapshot(now, first), decision(now), first, kill_switch_active=False)
    for seconds in (1, 5, 9, 13, 20, 30):
        stamp = now + timedelta(seconds=seconds)
        chain = option_chain(stamp, bid=1.95, ask=2.00)
        result = bot.process(snapshot(stamp, chain, data_ready=False), decision(stamp), chain, kill_switch_active=False)
        assert result.action in {"DATA WATCH", "DATA DEFENSE"}
        assert db.get_open_paper_trade() is not None
