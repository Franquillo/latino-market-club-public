from __future__ import annotations

from enum import Enum


class TradingMode(str, Enum):
    SHADOW = "SHADOW"
    SIMULATED = "SIMULATED"
    LIVE = "LIVE"


class SignalAction(str, Enum):
    BUY_CALL = "BUY_CALL"
    BUY_PUT = "BUY_PUT"
    HOLD = "HOLD"
    EXIT = "EXIT"


class InstrumentType(str, Enum):
    LONG_CALL = "LONG_CALL"
    LONG_PUT = "LONG_PUT"


class OrderType(str, Enum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"
