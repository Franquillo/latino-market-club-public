from datetime import datetime
from zoneinfo import ZoneInfo

from lmc_agent_trader.market_clock import market_session_details


ET = ZoneInfo("America/New_York")


def test_exchange_holiday_is_closed():
    details = market_session_details(datetime(2026, 12, 25, 10, 0, tzinfo=ET))
    assert details.label == "CLOSED"
    assert not details.is_trading_day


def test_early_close_is_detected():
    details = market_session_details(datetime(2026, 11, 27, 12, 0, tzinfo=ET))
    assert details.label == "REGULAR"
    assert details.early_close
    after = market_session_details(datetime(2026, 11, 27, 14, 0, tzinfo=ET))
    assert after.label == "AFTER_HOURS"
