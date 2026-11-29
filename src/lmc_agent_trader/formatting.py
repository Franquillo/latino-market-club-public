from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

EASTERN = ZoneInfo("America/New_York")
_MISSING_TEXT = {"", "None", "nan", "NaN", "NaT"}


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value in _MISSING_TEXT:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _number(value: Any) -> float | None:
    if _is_missing(value):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None




def _decimal(value: Any, digits: int) -> Decimal | None:
    amount = _number(value)
    if amount is None:
        return None
    try:
        quantum = Decimal("1").scaleb(-digits)
        return Decimal(str(amount)).quantize(quantum, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None

def parse_datetime(value: Any, *, assume_timezone: ZoneInfo | timezone = timezone.utc) -> datetime | None:
    if _is_missing(value):
        return None
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = pd.to_datetime(text, utc=False).to_pydatetime()
            except Exception:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=assume_timezone)
    return parsed


def human_date(value: Any, *, timezone_name: ZoneInfo = EASTERN) -> str:
    if isinstance(value, date) and not isinstance(value, datetime):
        local_date = value
    elif isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        try:
            local_date = date.fromisoformat(value.strip())
        except ValueError:
            local_date = None
    else:
        parsed = parse_datetime(value)
        local_date = None if parsed is None else parsed.astimezone(timezone_name).date()
    if local_date is None:
        return "—" if _is_missing(value) else str(value)
    return f"{local_date.strftime('%B')} {local_date.day} {local_date.year}"


def human_time(
    value: Any,
    *,
    timezone_name: ZoneInfo = EASTERN,
    include_seconds: bool = False,
    include_zone: bool = True,
) -> str:
    parsed = parse_datetime(value)
    if parsed is None:
        return "—" if _is_missing(value) else str(value)
    localized = parsed.astimezone(timezone_name)
    clock = localized.strftime("%I:%M:%S %p" if include_seconds else "%I:%M %p").lstrip("0")
    return f"{clock} ET" if include_zone else clock


def human_datetime(
    value: Any,
    *,
    timezone_name: ZoneInfo = EASTERN,
    include_seconds: bool = False,
    include_zone: bool = True,
) -> str:
    parsed = parse_datetime(value)
    if parsed is None:
        return "—" if _is_missing(value) else str(value)
    return (
        f"{human_date(parsed, timezone_name=timezone_name)} · "
        f"{human_time(parsed, timezone_name=timezone_name, include_seconds=include_seconds, include_zone=include_zone)}"
    )


def format_money(value: Any, *, signed: bool = False, digits: int = 2) -> str:
    amount = _decimal(value, digits)
    if amount is None:
        return "—"
    sign = "-" if amount < 0 else "+" if signed and amount > 0 else ""
    return f"{sign}${abs(amount):,.{digits}f}"


def format_percent(value: Any, *, signed: bool = False, digits: int = 2) -> str:
    amount = _decimal(value, digits)
    if amount is None:
        return "—"
    sign = "+" if signed and amount > 0 else ""
    return f"{sign}{amount:,.{digits}f}%"


def format_number(value: Any, *, digits: int = 2, signed: bool = False, grouping: bool = True) -> str:
    amount = _decimal(value, digits)
    if amount is None:
        return "—"
    sign = "+" if signed and amount > 0 else ""
    grouping_flag = "," if grouping else ""
    return f"{sign}{amount:{grouping_flag}.{digits}f}"


def format_integer(value: Any, *, grouping: bool = True) -> str:
    amount = _number(value)
    if amount is None:
        return "—"
    return f"{int(round(amount)):,}" if grouping else str(int(round(amount)))


def format_score(value: Any, *, digits: int = 1, suffix: str = "/100") -> str:
    amount = _decimal(value, digits)
    if amount is None:
        return "—"
    return f"{amount:.{digits}f}{suffix}"


def format_r_multiple(value: Any, *, digits: int = 2) -> str:
    amount = _decimal(value, digits)
    if amount is None:
        return "—"
    sign = "+" if amount > 0 else ""
    return f"{sign}{amount:.{digits}f}R"


def format_duration(seconds: Any, *, include_seconds: bool = True) -> str:
    total = _number(seconds)
    if total is None:
        return "—"
    total_seconds = max(0, int(round(total)))
    days, remainder = divmod(total_seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if include_seconds and (secs or not parts):
        parts.append(f"{secs}s")
    return " ".join(parts) or "0s"


def format_age_seconds(seconds: Any) -> str:
    text = format_duration(seconds)
    return "timestamp unavailable" if text == "—" else f"{text} old"


def _column_key(column: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(column).strip().lower()).strip("_")


def format_display_value(column: Any, value: Any) -> Any:
    """Format a copied display value without changing stored/raw evidence.

    The rules are deliberately based on semantic column names. Raw CSV/JSON data
    remains numeric and ISO-formatted for analysis, while dashboard tables become
    consistent and readable.
    """
    if _is_missing(value):
        return "—"
    key = _column_key(column)

    date_only = (
        key.endswith("_date")
        or key in {"date", "expiration", "expiration_date", "trading_date_et", "session_date"}
    )
    timestamp_like = (
        key.endswith("_at")
        or key.endswith("_timestamp")
        or "datetime" in key
        or key in {"opened", "closed", "observed_at", "marked_at", "created_at", "updated_at", "generated_at"}
    )
    if date_only:
        return human_date(value)
    if timestamp_like:
        return human_datetime(value, include_seconds=True)

    if "r_multiple" in key or key in {"r", "realized_r", "current_r"}:
        return format_r_multiple(value)
    if "percent" in key or key.endswith("_pct") or key in {"win_rate", "change", "return"}:
        return format_percent(value, signed=any(token in key for token in ("change", "return", "pnl")))
    if any(token in key for token in ("pnl", "price", "bid", "ask", "stop", "target", "fee", "dollars", "premium", "cost")):
        return format_money(value, signed="pnl" in key or "profit" in key or "loss" in key)
    if key == "strike" or key.endswith("_strike"):
        return format_money(value)
    if "duration" in key or key.endswith("_seconds") or key in {"seconds_open", "age_seconds"}:
        return format_duration(value)
    if key.endswith("_minutes") or key in {"held_minutes", "hold_minutes"}:
        numeric = _number(value)
        return "—" if numeric is None else format_duration(numeric * 60)
    if any(token in key for token in ("score", "confidence", "alignment", "strength")):
        return format_score(value)
    if key == "delta" or key.endswith("_delta"):
        return format_number(value, digits=2, grouping=False)
    if any(token in key for token in ("volume", "open_interest", "count", "quantity", "contracts", "trades", "sessions")):
        return format_integer(value)
    if key in {"id", "trade_id", "shadow_trade_id", "opportunity_id"} or key.endswith("_id"):
        return format_integer(value, grouping=False)
    if "ratio" in key or "factor" in key:
        return format_number(value, digits=2)
    if isinstance(value, bool):
        return "YES" if value else "NO"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, int) or float(value).is_integer():
            return format_integer(value)
        return format_number(value, digits=2)
    return value


def format_display_frame(frame: pd.DataFrame) -> pd.DataFrame:
    displayed = frame.copy()
    for column in displayed.columns:
        displayed[column] = displayed[column].map(lambda value, col=column: format_display_value(col, value))
    return displayed
