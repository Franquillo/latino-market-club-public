from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from lmc_agent_trader.enums import InstrumentType, OrderType, TradingMode
from lmc_agent_trader.models import RiskState, TradeIntent
from lmc_agent_trader.risk import RiskGovernor


CONFIG = {
    "allowed_underlyings": ["QQQ"],
    "allowed_instruments": ["LONG_CALL", "LONG_PUT"],
    "max_contracts_per_trade": 1,
    "max_open_positions": 1,
    "max_trades_per_day": 2,
    "max_consecutive_losses": 2,
    "max_daily_loss_dollars": 75.0,
    "max_weekly_loss_dollars": 200.0,
    "max_quote_age_seconds": 15,
    "max_future_quote_seconds": 5,
    "min_reward_to_risk": 1.5,
    "max_option_spread_dollars": 0.15,
    "entry_start_et": "09:45",
    "entry_cutoff_et": "15:15",
    "allow_market_orders": False,
}


def intent(timestamp, quantity=1):
    return TradeIntent(
        symbol="QQQ",
        instrument=InstrumentType.LONG_CALL,
        quantity=quantity,
        order_type=OrderType.LIMIT,
        entry_price=2.00,
        stop_price=1.70,
        target_price=2.50,
        quote_timestamp=timestamp,
        option_bid=1.99,
        option_ask=2.01,
    )


def market_time():
    eastern = ZoneInfo("America/New_York")
    return datetime(2026, 8, 4, 10, 30, tzinfo=eastern).astimezone(timezone.utc)


def test_approves_valid_shadow_intent():
    now = market_time()
    decision = RiskGovernor(CONFIG, TradingMode.SHADOW).evaluate(
        intent(now), RiskState(), now=now
    )
    assert decision.approved


def test_blocks_contract_limit():
    now = market_time()
    decision = RiskGovernor(CONFIG, TradingMode.SHADOW).evaluate(
        intent(now, quantity=2), RiskState(), now=now
    )
    assert not decision.approved
    assert "Contract limit exceeded" in decision.reasons


def test_blocks_stale_quote():
    now = market_time()
    stale = now.replace(minute=29)
    decision = RiskGovernor(CONFIG, TradingMode.SHADOW).evaluate(
        intent(stale), RiskState(), now=now
    )
    assert not decision.approved
    assert "Quote is stale" in decision.reasons


def test_live_mode_is_locked():
    now = market_time()
    decision = RiskGovernor(CONFIG, TradingMode.LIVE).evaluate(
        intent(now), RiskState(), now=now
    )
    assert not decision.approved
    assert "Live execution is intentionally unavailable in this release" in decision.reasons


def test_allows_small_future_clock_skew():
    from datetime import timedelta
    now = market_time()
    quote = now + timedelta(seconds=4)
    decision = RiskGovernor(CONFIG, TradingMode.SHADOW).evaluate(
        intent(quote), RiskState(), now=now
    )
    assert decision.approved


def test_blocks_excessive_future_timestamp():
    from datetime import timedelta
    now = market_time()
    quote = now + timedelta(seconds=6)
    decision = RiskGovernor(CONFIG, TradingMode.SHADOW).evaluate(
        intent(quote), RiskState(), now=now
    )
    assert not decision.approved
    assert any("in the future" in reason for reason in decision.reasons)


def test_consecutive_loss_shutdown_can_be_disabled():
    now = market_time()
    config = {**CONFIG, "consecutive_loss_shutdown_enabled": False}
    decision = RiskGovernor(config, TradingMode.SHADOW).evaluate(
        intent(now), RiskState(consecutive_losses=9), now=now
    )
    assert decision.approved


def test_consecutive_loss_shutdown_message_is_daily():
    now = market_time()
    config = {**CONFIG, "consecutive_loss_shutdown_enabled": True}
    decision = RiskGovernor(config, TradingMode.SHADOW).evaluate(
        intent(now), RiskState(consecutive_losses=2), now=now
    )
    assert not decision.approved
    assert "Daily consecutive-loss shutdown reached" in decision.reasons


def test_green_day_protection_stops_after_three_nonconsecutive_losses_since_peak():
    now = market_time()
    config = {
        **CONFIG,
        "green_day_protection_enabled": True,
        "green_day_activation_pnl_dollars": 300.0,
        "green_day_activation_single_trade_r": 3.0,
        "green_day_max_losses_since_peak": 3,
        "green_day_min_peak_pnl_for_giveback": 300.0,
        "green_day_max_peak_giveback_fraction": 0.50,
    }
    state = RiskState(
        daily_pnl=650.0,
        daily_peak_pnl=800.0,
        losses_since_daily_peak=3,
        best_trade_r_today=3.2,
    )
    decision = RiskGovernor(config, TradingMode.SHADOW).evaluate(intent(now), state, now=now)
    assert not decision.approved
    assert any("Green Day Protection reached 3 losing trades" in reason for reason in decision.reasons)


def test_green_day_protection_blocks_large_peak_giveback_before_failure_budget():
    now = market_time()
    config = {
        **CONFIG,
        "green_day_protection_enabled": True,
        "green_day_activation_pnl_dollars": 300.0,
        "green_day_activation_single_trade_r": 3.0,
        "green_day_max_losses_since_peak": 3,
        "green_day_min_peak_pnl_for_giveback": 300.0,
        "green_day_max_peak_giveback_fraction": 0.30,
    }
    state = RiskState(
        daily_pnl=540.0,
        daily_peak_pnl=800.0,
        losses_since_daily_peak=2,
        best_trade_r_today=3.2,
    )
    decision = RiskGovernor(config, TradingMode.SHADOW).evaluate(intent(now), state, now=now)
    assert not decision.approved
    assert any("peak-P&L giveback limit reached" in reason for reason in decision.reasons)
