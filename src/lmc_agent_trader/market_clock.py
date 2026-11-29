from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import pandas as pd

EASTERN = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class MarketSessionDetails:
    label: str
    is_trading_day: bool
    session_open: datetime | None
    session_close: datetime | None
    early_close: bool


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def as_eastern(value: datetime) -> datetime:
    return as_utc(value).astimezone(EASTERN)


def market_session_details(value: datetime | None = None) -> MarketSessionDetails:
    current_utc = as_utc(value or datetime.now(timezone.utc))
    current_et = current_utc.astimezone(EASTERN)

    try:
        import exchange_calendars as xcals

        calendar = xcals.get_calendar("XNYS")
        session = pd.Timestamp(current_et.date())
        if not calendar.is_session(session):
            return MarketSessionDetails("CLOSED", False, None, None, False)

        open_utc = calendar.session_open(session).to_pydatetime().astimezone(timezone.utc)
        close_utc = calendar.session_close(session).to_pydatetime().astimezone(timezone.utc)
        close_et = close_utc.astimezone(EASTERN)
        early_close = close_et.time().replace(tzinfo=None) < time(16, 0)

        if current_utc < open_utc:
            label = "PREMARKET" if current_et.time().replace(tzinfo=None) >= time(4, 0) else "CLOSED"
        elif current_utc < close_utc:
            label = "REGULAR"
        elif current_et.time().replace(tzinfo=None) < time(20, 0):
            label = "AFTER_HOURS"
        else:
            label = "CLOSED"

        return MarketSessionDetails(label, True, open_utc, close_utc, early_close)
    except Exception:
        # Safe fallback: if calendar loading ever fails, preserve read-only visibility
        # but never claim holiday awareness.
        if current_et.weekday() >= 5:
            return MarketSessionDetails("CLOSED", False, None, None, False)
        clock = current_et.time().replace(tzinfo=None)
        if time(4, 0) <= clock < time(9, 30):
            label = "PREMARKET"
        elif time(9, 30) <= clock < time(16, 0):
            label = "REGULAR"
        elif time(16, 0) <= clock < time(20, 0):
            label = "AFTER_HOURS"
        else:
            label = "CLOSED"
        return MarketSessionDetails(label, True, None, None, False)


def market_session(value: datetime | None = None) -> str:
    return market_session_details(value).label
