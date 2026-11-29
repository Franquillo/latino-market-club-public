from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class ConnectionStatus:
    provider_label: str
    provider_tone: str
    oauth_label: str
    oauth_tone: str
    detail: str


def _parse_utc(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def derive_connection_status(
    *,
    provider: str,
    credentials_present: bool,
    token_present: bool,
    last_success_utc: str = "",
    last_error_utc: str = "",
    poll_seconds: int = 60,
    now: datetime | None = None,
) -> ConnectionStatus:
    """Create honest dashboard labels from observed connection state.

    A credential or token file alone never counts as a validated connection.
    A successful market-data cycle is required for the green CONNECTED and
    VALIDATED states.
    """

    normalized = (provider or "mock").strip().lower()
    if normalized != "schwab":
        return ConnectionStatus(
            provider_label="DATA: MOCK",
            provider_tone="gold",
            oauth_label="OAUTH: NOT USED",
            oauth_tone="gold",
            detail="Mock market-data provider selected",
        )

    if not credentials_present:
        return ConnectionStatus(
            provider_label="DATA: SCHWAB BLOCKED",
            provider_tone="red",
            oauth_label="OAUTH: UNAVAILABLE",
            oauth_tone="red",
            detail="Schwab app key or secret is missing",
        )

    if not token_present:
        return ConnectionStatus(
            provider_label="DATA: SCHWAB BLOCKED",
            provider_tone="red",
            oauth_label="OAUTH: MISSING",
            oauth_tone="red",
            detail="Schwab OAuth token is missing",
        )

    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    success_at = _parse_utc(last_success_utc)
    error_at = _parse_utc(last_error_utc)

    if error_at is not None and (success_at is None or error_at > success_at):
        return ConnectionStatus(
            provider_label="DATA: SCHWAB ERROR",
            provider_tone="red",
            oauth_label="OAUTH: CHECK",
            oauth_tone="red",
            detail=f"Last API cycle failed at {error_at.strftime('%I:%M:%S %p UTC')}",
        )

    if success_at is None:
        return ConnectionStatus(
            provider_label="DATA: SCHWAB PENDING",
            provider_tone="gold",
            oauth_label="OAUTH: TOKEN PRESENT",
            oauth_tone="gold",
            detail="Waiting for the first successful Schwab API cycle",
        )

    age_seconds = max(0, int((current - success_at).total_seconds()))
    freshness_limit = max(180, int(poll_seconds) * 3)
    if age_seconds <= freshness_limit:
        return ConnectionStatus(
            provider_label="DATA: SCHWAB CONNECTED",
            provider_tone="green",
            oauth_label="OAUTH: VALIDATED",
            oauth_tone="green",
            detail=f"Last API success {age_seconds}s ago",
        )

    return ConnectionStatus(
        provider_label="DATA: SCHWAB STALE",
        provider_tone="gold",
        oauth_label="OAUTH: LAST VALID",
        oauth_tone="gold",
        detail=f"Last API success {age_seconds}s ago",
    )
