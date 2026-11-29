from __future__ import annotations

from datetime import datetime, time, timezone
import math
from typing import Any
from zoneinfo import ZoneInfo

from ..enums import OrderType, TradingMode
from ..models import RiskDecision, RiskState, TradeIntent


EASTERN = ZoneInfo("America/New_York")


class RiskGovernor:
    def __init__(self, config: dict[str, Any], mode: TradingMode):
        self.config = config
        self.mode = mode

    def evaluate(
        self,
        intent: TradeIntent,
        state: RiskState,
        *,
        now: datetime | None = None,
    ) -> RiskDecision:
        reasons: list[str] = []
        current = now or datetime.now(timezone.utc)
        current_et = _as_eastern(current)

        if state.kill_switch_active:
            reasons.append("Manual kill switch is active")
        if intent.symbol not in self.config["allowed_underlyings"]:
            reasons.append(f"Underlying {intent.symbol} is not allowed")
        if intent.instrument.value not in self.config["allowed_instruments"]:
            reasons.append(f"Instrument {intent.instrument.value} is not allowed")
        if intent.quantity < 1:
            reasons.append("Quantity must be at least 1")
        if intent.quantity > int(self.config["max_contracts_per_trade"]):
            reasons.append("Contract limit exceeded")

        price_fields = (
            ("Entry price", intent.entry_price, True),
            ("Stop price", intent.stop_price, False),
            ("Target price", intent.target_price, False),
        )
        for label, value, strictly_positive in price_fields:
            if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                reasons.append(f"{label} must be a finite number")
            elif (strictly_positive and float(value) <= 0) or (not strictly_positive and float(value) < 0):
                reasons.append(f"{label} is invalid")
        if all(math.isfinite(float(value)) for value in (intent.entry_price, intent.stop_price)):
            if float(intent.stop_price) >= float(intent.entry_price):
                reasons.append("Stop price must be below entry price for a long option")
        for label, value in (("Option bid", intent.option_bid), ("Option ask", intent.option_ask)):
            if value is None:
                continue
            if not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
                reasons.append(f"{label} is invalid or non-finite")
        if (
            intent.option_bid is not None and intent.option_ask is not None
            and math.isfinite(float(intent.option_bid)) and math.isfinite(float(intent.option_ask))
            and float(intent.option_ask) < float(intent.option_bid)
        ):
            reasons.append("Option quote is crossed")
        if state.open_positions >= int(self.config["max_open_positions"]):
            reasons.append("Open-position limit reached")
        if state.trades_today >= int(self.config["max_trades_per_day"]):
            reasons.append("Daily trade-count limit reached")
        if bool(self.config.get("consecutive_loss_shutdown_enabled", True)):
            if state.consecutive_losses >= int(self.config["max_consecutive_losses"]):
                reasons.append("Daily consecutive-loss shutdown reached")
        if state.daily_pnl <= -float(self.config["max_daily_loss_dollars"]):
            reasons.append("Daily loss limit reached")
        if state.weekly_pnl <= -float(self.config["max_weekly_loss_dollars"]):
            reasons.append("Weekly loss limit reached")

        # Green Day Protection is separate from the ordinary consecutive-loss
        # stop. Once a large winner or a strong realized day activates it, failed
        # attempts are counted from the realized P&L high-water mark. Small wins
        # below that peak do not reset the failure budget.
        if bool(self.config.get("green_day_protection_enabled", True)):
            activation_pnl = float(self.config.get("green_day_activation_pnl_dollars", 300.0))
            activation_r = float(self.config.get("green_day_activation_single_trade_r", 3.0))
            active = (
                state.daily_peak_pnl >= activation_pnl
                or state.best_trade_r_today >= activation_r
            )
            if active:
                max_failures = int(self.config.get("green_day_max_losses_since_peak", 3))
                if state.losses_since_daily_peak >= max_failures:
                    reasons.append(
                        f"Green Day Protection reached {max_failures} losing trades since the daily P&L high-water mark"
                    )
                peak = max(0.0, float(state.daily_peak_pnl))
                min_peak = float(self.config.get("green_day_min_peak_pnl_for_giveback", activation_pnl))
                giveback_fraction = float(self.config.get("green_day_max_peak_giveback_fraction", 0.30))
                if peak >= min_peak and peak > 0:
                    giveback = max(0.0, peak - float(state.daily_pnl))
                    if giveback / peak >= giveback_fraction - 1e-9:
                        reasons.append(
                            "Green Day Protection peak-P&L giveback limit reached "
                            f"(${giveback:.2f} from ${peak:.2f} peak; {100.0 * giveback / peak:.1f}%)"
                        )
        if intent.order_type is OrderType.MARKET and not self.config["allow_market_orders"]:
            reasons.append("Market orders are disabled")
        if bool(self.config.get("enforce_min_reward_to_risk", True)):
            if all(math.isfinite(float(value)) for value in (intent.entry_price, intent.stop_price, intent.target_price)):
                if intent.reward_to_risk + 1e-9 < float(self.config["min_reward_to_risk"]):
                    reasons.append("Reward-to-risk is below the minimum")

        quote_age = (current - _as_utc(intent.quote_timestamp)).total_seconds()
        future_tolerance = float(self.config.get("max_future_quote_seconds", 5))
        if quote_age < -future_tolerance:
            reasons.append(
                f"Quote timestamp is {abs(quote_age):.1f}s in the future "
                f"(tolerance {future_tolerance:.0f}s)"
            )
        if quote_age > int(self.config["max_quote_age_seconds"]):
            reasons.append("Quote is stale")

        if (
            intent.option_bid is not None and intent.option_ask is not None
            and math.isfinite(float(intent.option_bid)) and math.isfinite(float(intent.option_ask))
            and float(intent.option_ask) >= float(intent.option_bid)
        ):
            spread = float(intent.option_ask) - float(intent.option_bid)
            if spread > float(self.config["max_option_spread_dollars"]):
                reasons.append("Option bid-ask spread is too wide")

        start = _parse_hhmm(self.config["entry_start_et"])
        cutoff = _parse_hhmm(self.config["entry_cutoff_et"])
        if current_et.weekday() >= 5:
            reasons.append("Market-entry rules prohibit weekend trading")
        if not (start <= current_et.time().replace(tzinfo=None) <= cutoff):
            reasons.append("Outside the approved entry window")

        if self.mode is TradingMode.LIVE:
            reasons.append("Live execution is intentionally unavailable in this release")

        return RiskDecision(approved=not reasons, reasons=tuple(reasons))


def _parse_hhmm(value: str) -> time:
    hour, minute = (int(part) for part in value.split(":", maxsplit=1))
    return time(hour=hour, minute=minute)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _as_eastern(value: datetime) -> datetime:
    return _as_utc(value).astimezone(EASTERN)
