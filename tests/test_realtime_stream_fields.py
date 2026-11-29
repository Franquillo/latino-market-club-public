from __future__ import annotations

from enum import Enum

from lmc_agent_trader.realtime.service import _equity_fields, _option_fields


class _Equity(Enum):
    SYMBOL = 0
    BID_PRICE = 1
    ASK_PRICE = 2
    LAST_PRICE = 3
    MARK = 33
    QUOTE_TIME_MILLIS = 34
    TRADE_TIME_MILLIS = 35


class _Option(Enum):
    SYMBOL = 0
    BID_PRICE = 2
    ASK_PRICE = 3
    LAST_PRICE = 4
    MARK = 37
    QUOTE_TIME_MILLIS = 38
    TRADE_TIME_MILLIS = 39


class _FakeStream:
    LevelOneEquityFields = _Equity
    LevelOneOptionFields = _Option


def test_requested_fields_include_mark_and_timestamps() -> None:
    stream = _FakeStream()
    assert _Equity.MARK in _equity_fields(stream)
    fields = _option_fields(stream)
    assert _Option.MARK in fields
    assert _Option.QUOTE_TIME_MILLIS in fields
    assert _Option.TRADE_TIME_MILLIS in fields
