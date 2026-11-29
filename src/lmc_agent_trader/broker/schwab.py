from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..models import QuoteSnapshot
from ..settings import Settings
from ..token_lifecycle import (
    inspect_schwab_token,
    is_terminal_schwab_auth_error,
    mark_schwab_token_rejected,
)


class SchwabBroker:
    """Read-only Schwab adapter for v0.3.0.

    Order-placement, replacement, and cancellation methods remain intentionally
    absent. This adapter can only read account and market data.
    """

    def __init__(self, settings: Settings):
        if not settings.schwab_credentials_present:
            raise ValueError("Schwab app key and app secret are missing from .env")
        self.settings = settings
        self.settings.schwab_token_path.parent.mkdir(parents=True, exist_ok=True)
        self._client: Any | None = None
        self._client_generation: str | None = None

    def _get_client(self) -> Any:
        # Inspect the token on every broker call. This is intentionally cheap and
        # lets a long-lived Streamlit process notice a brand-new OAuth token
        # without keeping the old Authlib client alive in memory.
        lifecycle = inspect_schwab_token(self.settings.schwab_token_path)
        if not lifecycle.usable:
            self._client = None
            self._client_generation = None
            raise RuntimeError(
                f"{lifecycle.label}: {lifecycle.detail} {lifecycle.action}"
            )

        generation = lifecycle.created_at or lifecycle.estimated_expiration_at or "unknown"
        if self._client is not None and self._client_generation == generation:
            return self._client

        # A successful re-authorization replaces the token file and changes the
        # creation timestamp. Rebuild the cached schwab-py client immediately.
        self._client = None
        self._client_generation = None

        try:
            from schwab import auth
        except ImportError as exc:
            raise RuntimeError(
                "schwab-py is not installed. Run bash scripts/bootstrap.sh first."
            ) from exc

        # The persistent engine must never launch an interactive OAuth browser
        # in the background. Re-authorization is an explicit maintenance action
        # performed with REAUTHORIZE_SCHWAB.command. schwab-py still refreshes
        # the 30-minute access token automatically and writes updates to disk.
        self._client = auth.client_from_token_file(
            str(self.settings.schwab_token_path),
            self.settings.schwab_app_key,
            self.settings.schwab_app_secret,
            enforce_enums=True,
        )
        if self.settings.schwab_token_path.exists():
            os.chmod(self.settings.schwab_token_path, 0o600)
        self._client_generation = generation
        return self._client

    def _call(self, operation: str, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a Schwab call and persist terminal OAuth rejection safely."""
        try:
            return function(*args, **kwargs)
        except Exception as exc:
            if is_terminal_schwab_auth_error(exc):
                mark_schwab_token_rejected(self.settings.schwab_token_path)
                self._client = None
                self._client_generation = None
                raise RuntimeError(
                    "Schwab authorization is invalid, expired, or revoked. "
                    "Run REAUTHORIZE_SCHWAB.command now."
                ) from exc
            raise

    @staticmethod
    def _json_response(response: Any, operation: str) -> Any:
        try:
            response.raise_for_status()
        except Exception as exc:
            status = getattr(response, "status_code", "unknown")
            body = getattr(response, "text", "")
            raise RuntimeError(
                f"Schwab {operation} failed with status {status}: {body[:500]}"
            ) from exc
        return response.json()

    def get_raw_client(self) -> Any:
        """Return the authenticated schwab-py client for the single Streamer service."""
        return self._get_client()

    def healthcheck(self) -> dict[str, Any]:
        client = self._get_client()
        response = self._call("healthcheck", client.get_quote, "QQQ")
        self._json_response(response, "healthcheck")
        return {"ok": True, "provider": "schwab", "message": "Schwab API connected"}

    def get_quote(self, symbol: str) -> QuoteSnapshot:
        upper = symbol.upper()
        client = self._get_client()
        if any(not character.isalnum() for character in upper):
            response = self._call("quote request", client.get_quotes, [upper])
        else:
            response = self._call("quote request", client.get_quote, upper)
        payload = self._json_response(response, "quote request")
        item = payload.get(upper, payload)
        quote = item.get("quote", {}) if isinstance(item, dict) else {}
        regular = item.get("regular", {}) if isinstance(item, dict) else {}

        price = _first_number(
            quote.get("lastPrice"),
            quote.get("mark"),
            regular.get("regularMarketLastPrice"),
        )
        bid = _optional_number(quote.get("bidPrice"))
        ask = _optional_number(quote.get("askPrice"))
        if price is None:
            raise RuntimeError(f"Unable to locate a usable price in {symbol} quote")

        timestamp_ms = (
            quote.get("quoteTime")
            or quote.get("tradeTime")
            or item.get("quoteTimeInLong") if isinstance(item, dict) else None
        )
        timestamp = (
            datetime.fromtimestamp(float(timestamp_ms) / 1000, tz=timezone.utc)
            if timestamp_ms
            else datetime.now(timezone.utc)
        )
        previous_close = _first_number(
            quote.get("closePrice"),
            regular.get("regularMarketPreviousClose"),
            regular.get("regularMarketLastPrice"),
        )
        net_change_percent = _first_number(
            quote.get("netPercentChange"),
            quote.get("markPercentChange"),
            regular.get("regularMarketPercentChange"),
        )
        if net_change_percent is None and previous_close not in (None, 0):
            net_change_percent = 100.0 * (price / previous_close - 1.0)

        return QuoteSnapshot(
            symbol=upper,
            price=price,
            bid=bid,
            ask=ask,
            timestamp=timestamp,
            previous_close=previous_close,
            net_change_percent=net_change_percent,
            open_price=_first_number(quote.get("openPrice"), regular.get("regularMarketOpen")),
            day_high=_first_number(quote.get("highPrice"), regular.get("regularMarketDayHigh")),
            day_low=_first_number(quote.get("lowPrice"), regular.get("regularMarketDayLow")),
            raw=payload,
        )

    def get_account_numbers(self) -> list[dict[str, Any]]:
        client = self._get_client()
        response = self._call("account-number request", client.get_account_numbers)
        payload = self._json_response(response, "account-number request")
        return payload if isinstance(payload, list) else []

    def get_accounts(self, include_positions: bool = True) -> list[dict[str, Any]]:
        client = self._get_client()
        fields = [client.Account.Fields.POSITIONS] if include_positions else None
        response = self._call("accounts request", client.get_accounts, fields=fields)
        payload = self._json_response(response, "accounts request")
        return payload if isinstance(payload, list) else []

    def get_option_chain(
        self, symbol: str, strike_count: int = 10
    ) -> dict[str, Any]:
        client = self._get_client()
        response = self._call(
            "option-chain request",
            client.get_option_chain,
            symbol.upper(),
            contract_type=client.Options.ContractType.ALL,
            strike_count=strike_count,
            include_underlying_quote=True,
            strategy=client.Options.Strategy.SINGLE,
        )
        payload = self._json_response(response, "option-chain request")
        return payload if isinstance(payload, dict) else {}

    def get_price_history(
        self,
        symbol: str,
        *,
        frequency_minutes: int = 1,
        lookback_days: int = 5,
        extended_hours: bool = False,
    ) -> dict[str, Any]:
        client = self._get_client()
        method_names = {
            1: "get_price_history_every_minute",
            5: "get_price_history_every_five_minutes",
            10: "get_price_history_every_ten_minutes",
            15: "get_price_history_every_fifteen_minutes",
            30: "get_price_history_every_thirty_minutes",
        }
        method_name = method_names.get(frequency_minutes)
        if method_name is None:
            raise ValueError("Supported price-history intervals: 1, 5, 10, 15, 30")
        method = getattr(client, method_name)
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(1, lookback_days))
        response = self._call(
            "price-history request",
            method,
            symbol.upper(),
            start_datetime=start,
            end_datetime=end,
            need_extended_hours_data=extended_hours,
            need_previous_close=True,
        )
        payload = self._json_response(response, "price-history request")
        return payload if isinstance(payload, dict) else {}

    def get_daily_price_history(
        self,
        symbol: str,
        *,
        lookback_days: int = 900,
    ) -> dict[str, Any]:
        """Read daily candles for higher-timeframe context.

        schwab-py exposes a daily convenience method in supported releases. A
        generic endpoint fallback is retained for compatibility.
        """
        client = self._get_client()
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(60, lookback_days))
        method = getattr(client, "get_price_history_every_day", None)
        if method is not None:
            response = self._call(
                "daily price-history request",
                method,
                symbol.upper(),
                start_datetime=start,
                end_datetime=end,
                need_extended_hours_data=False,
                need_previous_close=True,
            )
        else:
            generic = getattr(client, "get_price_history", None)
            if generic is None:
                raise RuntimeError("Installed schwab-py does not expose daily price history")
            response = self._call(
                "daily price-history request",
                generic,
                symbol.upper(),
                start_datetime=start,
                end_datetime=end,
                frequency_type=client.PriceHistory.FrequencyType.DAILY,
                frequency=client.PriceHistory.Frequency.DAILY,
                need_extended_hours_data=False,
                need_previous_close=True,
            )
        payload = self._json_response(response, "daily price-history request")
        return payload if isinstance(payload, dict) else {}


def _optional_number(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _first_number(*values: Any) -> float | None:
    for value in values:
        parsed = _optional_number(value)
        if parsed is not None:
            return parsed
    return None
