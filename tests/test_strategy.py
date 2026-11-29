from datetime import datetime, timezone

from lmc_agent_trader.enums import SignalAction
from lmc_agent_trader.models import MarketContext
from lmc_agent_trader.strategy import QQQBaselineStrategy


CONFIG = {
    "minimum_breadth_for_calls": 60.0,
    "maximum_breadth_for_puts": 40.0,
    "maximum_vix_change_for_calls": 1.0,
    "minimum_vix_change_for_puts": -1.0,
    "require_spx_confirmation": True,
}


def test_call_signal_when_all_rules_align():
    strategy = QQQBaselineStrategy(CONFIG)
    context = MarketContext(
        timestamp=datetime.now(timezone.utc),
        qqq_price=101,
        qqq_vwap=100,
        qqq_ema9=100.5,
        qqq_ema20=99.5,
        spx_above_vwap=True,
        breadth_percent=65,
        vix_change_percent=-0.5,
    )
    assert strategy.evaluate(context).action is SignalAction.BUY_CALL


def test_hold_when_context_is_mixed():
    strategy = QQQBaselineStrategy(CONFIG)
    context = MarketContext(
        timestamp=datetime.now(timezone.utc),
        qqq_price=101,
        qqq_vwap=100,
        qqq_ema9=100.5,
        qqq_ema20=99.5,
        spx_above_vwap=False,
        breadth_percent=50,
        vix_change_percent=2.0,
    )
    assert strategy.evaluate(context).action is SignalAction.HOLD
