from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Schwab documents the refresh-token term as approximately seven days.
# The actual server-side lifetime can end earlier, so the age countdown is an
# estimate only. Terminal OAuth rejection from Schwab always wins over age.
TOKEN_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
TOKEN_WARNING_REMAINING_SECONDS = 48 * 60 * 60
TOKEN_URGENT_REMAINING_SECONDS = 24 * 60 * 60
AUTH_REJECTION_MARKER_SUFFIX = ".auth-rejected.json"


@dataclass(frozen=True)
class TokenLifecycleStatus:
    state: str
    tone: str
    label: str
    detail: str
    action: str
    token_present: bool
    parsed: bool
    created_at: str | None
    estimated_expiration_at: str | None
    age_seconds: int | None
    remaining_seconds: int | None

    @property
    def usable(self) -> bool:
        return self.state in {"HEALTHY", "WARNING", "URGENT"}

    @property
    def action_required(self) -> bool:
        return self.state in {"URGENT", "EXPIRED", "REVOKED", "MISSING", "INVALID"}

    @property
    def startup_safe(self) -> bool:
        """Whether a new market session should start without re-authorization."""
        return self.state in {"HEALTHY", "WARNING"}

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    days, remainder = divmod(seconds, 24 * 60 * 60)
    hours, remainder = divmod(remainder, 60 * 60)
    minutes = remainder // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _status(
    *,
    state: str,
    tone: str,
    label: str,
    detail: str,
    action: str,
    token_present: bool,
    parsed: bool,
    created: datetime | None = None,
    age_seconds: int | None = None,
    remaining_seconds: int | None = None,
) -> TokenLifecycleStatus:
    expiration = created + timedelta(seconds=TOKEN_MAX_AGE_SECONDS) if created else None
    return TokenLifecycleStatus(
        state=state,
        tone=tone,
        label=label,
        detail=detail,
        action=action,
        token_present=token_present,
        parsed=parsed,
        created_at=created.isoformat() if created else None,
        estimated_expiration_at=expiration.isoformat() if expiration else None,
        age_seconds=age_seconds,
        remaining_seconds=remaining_seconds,
    )


def _marker_path(token_path: Path) -> Path:
    path = Path(token_path)
    return path.with_name(path.name + AUTH_REJECTION_MARKER_SUFFIX)


def _token_creation_timestamp(token_path: Path) -> float | None:
    try:
        payload = json.loads(Path(token_path).read_text())
        return float(payload.get("creation_timestamp"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError, AttributeError):
        return None


def is_terminal_schwab_auth_error(error: BaseException | str) -> bool:
    """Recognize server responses that require a brand-new OAuth login."""
    text = str(error).lower()
    terminal_markers = (
        "invalid_grant",
        "refresh token is invalid",
        "refresh token invalid",
        "refresh token is expired",
        "refresh token expired",
        "expired or revoked",
    )
    return any(marker in text for marker in terminal_markers)


def mark_schwab_token_rejected(token_path: Path) -> None:
    """Persist a secret-free terminal-auth marker for the current token only."""
    path = Path(token_path)
    creation_timestamp = _token_creation_timestamp(path)
    if creation_timestamp is None:
        return
    marker = _marker_path(path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "creation_timestamp": creation_timestamp,
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "reason": "refresh_token_rejected",
            },
            indent=2,
        )
    )
    try:
        marker.chmod(0o600)
    except OSError:
        pass


def clear_schwab_token_rejection(token_path: Path) -> None:
    try:
        _marker_path(Path(token_path)).unlink()
    except FileNotFoundError:
        pass


def _marker_matches_token(token_path: Path, creation_timestamp: float) -> bool:
    marker = _marker_path(Path(token_path))
    try:
        payload = json.loads(marker.read_text())
        marked_timestamp = float(payload.get("creation_timestamp"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError, AttributeError):
        return False
    return abs(marked_timestamp - creation_timestamp) < 0.001


def inspect_schwab_token(
    token_path: Path,
    *,
    now: datetime | None = None,
) -> TokenLifecycleStatus:
    """Read schwab-py's metadata wrapper without exposing token secrets.

    ``creation_timestamp`` provides only an estimated lifecycle. If Schwab has
    already rejected the refresh token, the secret-free rejection marker is
    authoritative and the token is reported as REVOKED immediately.
    """

    path = Path(token_path)
    if not path.exists():
        return _status(
            state="MISSING",
            tone="red",
            label="AUTH MISSING",
            detail="No Schwab OAuth token is stored.",
            action="Use REAUTHORIZE SCHWAB in Controls & connections, or run REAUTHORIZE_SCHWAB.command.",
            token_present=False,
            parsed=False,
        )

    payload = None
    for attempt in range(3):
        try:
            payload = json.loads(path.read_text())
            break
        except Exception:
            if attempt < 2:
                # schwab-py rewrites the file when the access token refreshes.
                # A tiny retry window avoids falsely reporting a partial write.
                time.sleep(0.02 * (attempt + 1))
    if payload is None:
        return _status(
            state="INVALID",
            tone="red",
            label="AUTH INVALID",
            detail="The Schwab token file cannot be parsed.",
            action="Use REAUTHORIZE SCHWAB in Controls & connections.",
            token_present=True,
            parsed=False,
        )

    if not isinstance(payload, dict) or "creation_timestamp" not in payload or "token" not in payload:
        return _status(
            state="INVALID",
            tone="red",
            label="AUTH FORMAT OLD",
            detail="The token does not contain schwab-py lifecycle metadata.",
            action="Use REAUTHORIZE SCHWAB in Controls & connections.",
            token_present=True,
            parsed=False,
        )

    try:
        creation_timestamp = float(payload["creation_timestamp"])
        created = datetime.fromtimestamp(creation_timestamp, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return _status(
            state="INVALID",
            tone="red",
            label="AUTH INVALID",
            detail="The token creation timestamp is invalid.",
            action="Use REAUTHORIZE SCHWAB in Controls & connections.",
            token_present=True,
            parsed=False,
        )

    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    raw_age = int((current - created).total_seconds())
    age_seconds = max(0, raw_age)
    remaining = TOKEN_MAX_AGE_SECONDS - age_seconds

    if _marker_matches_token(path, creation_timestamp):
        return _status(
            state="REVOKED",
            tone="red",
            label="REAUTHORIZE NOW",
            detail="Schwab rejected this refresh token as invalid, expired, or revoked. The age countdown is no longer relevant.",
            action="Run REAUTHORIZE_SCHWAB.command now before relying on market data.",
            token_present=True,
            parsed=True,
            created=created,
            age_seconds=age_seconds,
            remaining_seconds=remaining,
        )

    if raw_age < -300:
        return _status(
            state="INVALID",
            tone="red",
            label="AUTH CLOCK ERROR",
            detail="The token creation time is in the future. Check the Mac clock.",
            action="Correct the system clock, then re-authorize Schwab if needed.",
            token_present=True,
            parsed=True,
            created=created,
            age_seconds=raw_age,
            remaining_seconds=TOKEN_MAX_AGE_SECONDS - raw_age,
        )

    if remaining <= 0:
        return _status(
            state="EXPIRED",
            tone="red",
            label="AUTH EXPIRED",
            detail=f"Token age {_duration(age_seconds)}; Schwab's documented refresh window is approximately 7 days.",
            action="Use REAUTHORIZE SCHWAB in Controls & connections now.",
            token_present=True,
            parsed=True,
            created=created,
            age_seconds=age_seconds,
            remaining_seconds=remaining,
        )
    if remaining <= TOKEN_URGENT_REMAINING_SECONDS:
        return _status(
            state="URGENT",
            tone="orange",
            label="REAUTHORIZE NOW",
            detail=f"Only an estimated {_duration(remaining)} remains before the approximate 7-day boundary; Schwab can reject the token earlier.",
            action="Re-authorize now before starting or relying on the next market session.",
            token_present=True,
            parsed=True,
            created=created,
            age_seconds=age_seconds,
            remaining_seconds=remaining,
        )
    if remaining <= TOKEN_WARNING_REMAINING_SECONDS:
        return _status(
            state="WARNING",
            tone="gold",
            label="AUTH RENEW SOON",
            detail=f"Approximately {_duration(remaining)} remains before the 7-day refresh-token boundary.",
            action="Re-authorize after market hours today; do not wait for the final 24 hours.",
            token_present=True,
            parsed=True,
            created=created,
            age_seconds=age_seconds,
            remaining_seconds=remaining,
        )

    return _status(
        state="HEALTHY",
        tone="green",
        label="AUTH HEALTHY",
        detail=f"Approximately {_duration(remaining)} remains before re-authorization is recommended.",
        action="No action required.",
        token_present=True,
        parsed=True,
        created=created,
        age_seconds=age_seconds,
        remaining_seconds=remaining,
    )


def format_token_status(status: TokenLifecycleStatus) -> str:
    return f"{status.label} · {status.detail}"
