from __future__ import annotations

from typing import Any, Protocol

from ..models import QuoteSnapshot


class Broker(Protocol):
    def healthcheck(self) -> dict[str, Any]: ...

    def get_quote(self, symbol: str) -> QuoteSnapshot: ...

    def get_account_numbers(self) -> list[dict[str, Any]]: ...

    def get_accounts(self, include_positions: bool = True) -> list[dict[str, Any]]: ...

    def get_option_chain(
        self, symbol: str, strike_count: int = 10
    ) -> dict[str, Any]: ...

    def get_price_history(
        self,
        symbol: str,
        *,
        frequency_minutes: int = 1,
        lookback_days: int = 5,
        extended_hours: bool = False,
    ) -> dict[str, Any]: ...

    def get_daily_price_history(
        self,
        symbol: str,
        *,
        lookback_days: int = 900,
    ) -> dict[str, Any]: ...
