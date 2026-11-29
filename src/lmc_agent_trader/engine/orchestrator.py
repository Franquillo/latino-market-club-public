from __future__ import annotations

from ..models import MarketContext, StrategySignal
from ..storage.database import Database
from ..strategy.qqq_baseline import QQQBaselineStrategy


class TradingOrchestrator:
    """Runs analysis and journaling. It journals analysis only and has no broker order methods."""

    def __init__(self, strategy: QQQBaselineStrategy, database: Database):
        self.strategy = strategy
        self.database = database

    def analyze(self, context: MarketContext) -> StrategySignal:
        signal = self.strategy.evaluate(context)
        self.database.record_signal(signal)
        return signal
