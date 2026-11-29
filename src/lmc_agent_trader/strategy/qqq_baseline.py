from __future__ import annotations

from typing import Any

from ..enums import SignalAction
from ..models import MarketContext, StrategySignal


class QQQBaselineStrategy:
    """Transparent baseline strategy used to validate the data pipeline.

    This is not presented as a profitable strategy. It deliberately returns HOLD
    unless multiple confirmations align.
    """

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def evaluate(self, context: MarketContext) -> StrategySignal:
        call_checks = {
            "QQQ above VWAP": context.qqq_price > context.qqq_vwap,
            "QQQ above EMA9": context.qqq_price > context.qqq_ema9,
            "EMA9 above EMA20": context.qqq_ema9 > context.qqq_ema20,
            "Breadth supports calls": context.breadth_percent
            >= float(self.config["minimum_breadth_for_calls"]),
            "VIX is not accelerating": context.vix_change_percent
            <= float(self.config["maximum_vix_change_for_calls"]),
            "SPX confirms": context.spx_above_vwap
            if self.config.get("require_spx_confirmation", True)
            else True,
        }
        put_checks = {
            "QQQ below VWAP": context.qqq_price < context.qqq_vwap,
            "QQQ below EMA9": context.qqq_price < context.qqq_ema9,
            "EMA9 below EMA20": context.qqq_ema9 < context.qqq_ema20,
            "Breadth supports puts": context.breadth_percent
            <= float(self.config["maximum_breadth_for_puts"]),
            "VIX confirms risk-off": context.vix_change_percent
            >= abs(float(self.config["minimum_vix_change_for_puts"])),
            "SPX confirms": (not context.spx_above_vwap)
            if self.config.get("require_spx_confirmation", True)
            else True,
        }

        if all(call_checks.values()):
            return StrategySignal(
                action=SignalAction.BUY_CALL,
                confidence=_confidence(call_checks),
                reason="; ".join(call_checks.keys()),
                context=context,
            )
        if all(put_checks.values()):
            return StrategySignal(
                action=SignalAction.BUY_PUT,
                confidence=_confidence(put_checks),
                reason="; ".join(put_checks.keys()),
                context=context,
            )

        failed_call = [name for name, passed in call_checks.items() if not passed]
        failed_put = [name for name, passed in put_checks.items() if not passed]
        return StrategySignal(
            action=SignalAction.HOLD,
            confidence=0.0,
            reason=(
                "No complete setup. Call blockers: "
                + ", ".join(failed_call)
                + ". Put blockers: "
                + ", ".join(failed_put)
                + "."
            ),
            context=context,
        )


def _confidence(checks: dict[str, bool]) -> float:
    return round(100.0 * sum(checks.values()) / len(checks), 1)
