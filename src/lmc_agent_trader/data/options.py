from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from ..models import OptionCandidate


def _number(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _integer(value: Any) -> int:
    parsed = _number(value)
    return 0 if parsed is None else max(0, int(parsed))


def _timestamp(value: Any) -> datetime | None:
    parsed = _number(value)
    if parsed is None or parsed <= 0:
        return None
    try:
        return datetime.fromtimestamp(parsed / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def flatten_option_chain(chain: dict[str, Any] | Any, put_call: str) -> list[dict[str, Any]]:
    side = put_call.upper()
    if side not in {"CALL", "PUT"}:
        raise ValueError("put_call must be CALL or PUT")
    if not isinstance(chain, dict):
        return []
    map_name = "callExpDateMap" if side == "CALL" else "putExpDateMap"
    expiration_map = chain.get(map_name, {})
    if not isinstance(expiration_map, dict):
        return []
    contracts: list[dict[str, Any]] = []
    for expiration_key, strikes in expiration_map.items():
        if not isinstance(strikes, dict):
            continue
        expiration_text = str(expiration_key).split(":", maxsplit=1)[0]
        for strike_key, items in strikes.items():
            if not isinstance(items, (list, tuple)):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                normalized = dict(item)
                normalized["putCall"] = side
                normalized["expirationDateText"] = expiration_text
                normalized["strikePrice"] = _number(normalized.get("strikePrice", strike_key))
                contracts.append(normalized)
    return contracts


def _candidate_from_contract(
    contract: dict[str, Any],
    put_call: str,
    config: dict[str, Any],
    *,
    current: datetime,
    validate: bool,
) -> OptionCandidate | None:
    target_delta = abs(float(config.get("target_delta", 0.50)))
    min_delta = abs(float(config.get("min_abs_delta", 0.35)))
    max_delta = abs(float(config.get("max_abs_delta", 0.70)))
    allowed_dtes = config.get("allowed_dtes")
    if allowed_dtes is None:
        min_dte = int(config.get("min_dte", 0))
        max_dte = int(config.get("max_dte", 7))
        allowed_dtes = list(range(min_dte, max_dte + 1))
    allowed_dtes = [int(item) for item in allowed_dtes]
    preferred_dte = int(config.get("preferred_dte", allowed_dtes[0] if allowed_dtes else 0))

    min_volume = int(config.get("min_volume", 50))
    max_spread = float(config.get("max_spread_dollars", 0.20))
    max_spread_percent = float(config.get("max_spread_percent", 8.0))
    max_premium = float(config.get("max_premium_dollars", 10.0))
    max_quote_age = int(config.get("max_option_quote_age_seconds", 45))
    require_timestamp = bool(config.get("require_quote_timestamp", False))
    min_score = float(config.get("minimum_candidate_score", 0.0))
    target_volume = max(1, int(config.get("target_volume", 3000)))
    profile = str(config.get("profile_name", "Configured profile"))

    weights = config.get("score_weights", {})
    delta_weight = float(weights.get("delta", 0.35))
    spread_weight = float(weights.get("spread", 0.30))
    liquidity_weight = float(weights.get("liquidity", 0.25))
    dte_weight = float(weights.get("dte", 0.10))
    total_weight = max(delta_weight + spread_weight + liquidity_weight + dte_weight, 0.0001)

    bid = _number(contract.get("bid"))
    ask = _number(contract.get("ask"))
    mark = _number(contract.get("mark"))
    if mark is None and bid is not None and ask is not None:
        mark = (bid + ask) / 2.0
    spread = None if bid is None or ask is None else max(0.0, ask - bid)
    spread_percent = None if spread is None or mark in (None, 0) else 100.0 * spread / mark
    delta_raw = _number(contract.get("delta"))
    delta = None if delta_raw is None else abs(delta_raw)
    dte_value = _number(contract.get("daysToExpiration"))
    dte = -1 if dte_value is None else max(0, int(dte_value))
    volume = _integer(contract.get("totalVolume", contract.get("volume")))
    open_interest = _integer(contract.get("openInterest"))
    strike = _number(contract.get("strikePrice"))
    symbol = str(contract.get("symbol", "")).strip()
    expiration = str(contract.get("expirationDateText", ""))
    quote_timestamp = _timestamp(
        contract.get("quoteTimeInLong")
        or contract.get("quoteTime")
        or contract.get("tradeTimeInLong")
    )

    blockers: list[str] = []
    if not symbol or strike is None:
        blockers.append("missing symbol or strike")
    if validate and dte not in allowed_dtes:
        blockers.append("DTE outside configured profile")
    if validate and (delta is None or not (min_delta <= delta <= max_delta)):
        blockers.append("delta outside range")
    if bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
        blockers.append("invalid bid/ask")
    if validate and (spread is None or spread > max_spread):
        blockers.append("spread dollars too wide")
    if validate and (spread_percent is None or spread_percent > max_spread_percent):
        blockers.append("spread percent too wide")
    if validate and (mark is None or mark <= 0 or mark > max_premium):
        blockers.append("premium outside range")
    if validate and volume < min_volume:
        blockers.append("volume too low")
    if require_timestamp and quote_timestamp is None:
        blockers.append("option quote timestamp missing")
    if quote_timestamp is not None:
        quote_age = (current - quote_timestamp).total_seconds()
        if quote_age < -5 or quote_age > max_quote_age:
            blockers.append("option quote stale")
    if blockers:
        return None

    # Management quotes can be returned without scoring requirements.
    if not validate:
        return OptionCandidate(
            symbol=symbol,
            put_call=put_call.upper(),
            description=str(contract.get("description", symbol)),
            expiration_date=expiration,
            days_to_expiration=dte,
            strike=float(strike),
            delta=delta,
            bid=bid,
            ask=ask,
            mark=mark,
            volume=volume,
            open_interest=open_interest,
            spread=spread,
            score=0.0,
            reasons=("held-contract management quote",),
            spread_percent=spread_percent,
            estimated_debit=None if ask is None else round(ask * 100.0, 2),
            quote_timestamp=quote_timestamp,
            selection_profile=profile,
        )

    assert delta is not None and spread is not None and spread_percent is not None
    delta_component = max(0.0, 100.0 * (1.0 - abs(delta - target_delta) / max(target_delta, 0.01)))
    dollar_component = max(0.0, 1.0 - spread / max(max_spread, 0.01))
    percent_component = max(0.0, 1.0 - spread_percent / max(max_spread_percent, 0.01))
    spread_component = 100.0 * (0.45 * dollar_component + 0.55 * percent_component)
    volume_component = min(1.0, math.log1p(volume) / math.log1p(target_volume))
    liquidity_component = 100.0 * volume_component
    dte_component = max(0.0, 100.0 - 20.0 * abs(dte - preferred_dte))

    score = round(
        (
            delta_weight * delta_component
            + spread_weight * spread_component
            + liquidity_weight * liquidity_component
            + dte_weight * dte_component
        )
        / total_weight,
        1,
    )
    if score < min_score:
        return None

    return OptionCandidate(
        symbol=symbol,
        put_call=put_call.upper(),
        description=str(contract.get("description", symbol)),
        expiration_date=expiration,
        days_to_expiration=dte,
        strike=float(strike),
        delta=delta,
        bid=bid,
        ask=ask,
        mark=mark,
        volume=volume,
        open_interest=open_interest,
        spread=spread,
        score=score,
        reasons=(
            "nearest ITM/ATM strike",
            f"delta {delta:.2f}",
            f"spread ${spread:.2f} ({spread_percent:.1f}%)",
            f"volume {volume}",
            f"OI {open_interest} (informational)",
        ),
        spread_percent=spread_percent,
        estimated_debit=None if ask is None else round(ask * 100.0, 2),
        quote_timestamp=quote_timestamp,
        score_components=(
            ("Delta", round(delta_component, 1)),
            ("Spread", round(spread_component, 1)),
            ("Liquidity", round(liquidity_component, 1)),
            ("DTE", round(dte_component, 1)),
        ),
        selection_profile=profile,
    )


def select_option_candidate(
    chain: dict[str, Any],
    put_call: str,
    config: dict[str, Any],
    *,
    now: datetime | None = None,
    underlying_price: float | None = None,
) -> OptionCandidate | None:
    """Select the nearest valid ITM/ATM contract with one deeper-ITM fallback.

    Calls first try the highest strike <= QQQ, then exactly one lower strike.
    Puts first try the lowest strike >= QQQ, then exactly one higher strike.
    At an exact strike, both sides may first use that ATM strike. Open interest
    is informational only; it never blocks or scores a candidate.
    """
    side = put_call.upper()
    if side not in {"CALL", "PUT"}:
        raise ValueError("put_call must be CALL or PUT")
    if not isinstance(chain, dict):
        return None
    current = now or datetime.now(timezone.utc)
    current = current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current.astimezone(timezone.utc)
    price = _number(underlying_price)
    if price is None:
        price = _number(chain.get("underlyingPrice"))
    if price is None:
        return None

    allowed_dtes = config.get("allowed_dtes")
    if allowed_dtes is None:
        allowed_dtes = list(range(int(config.get("min_dte", 0)), int(config.get("max_dte", 7)) + 1))
    allowed_dtes = {int(value) for value in allowed_dtes}

    contracts = [
        item
        for item in flatten_option_chain(chain, side)
        if _number(item.get("daysToExpiration")) is not None
        and int(_number(item.get("daysToExpiration"))) in allowed_dtes
        and _number(item.get("strikePrice")) is not None
    ]
    if not contracts:
        return None

    epsilon = 1e-8
    strikes = sorted({float(item["strikePrice"]) for item in contracts})
    if side == "CALL":
        ordered_strikes = sorted(
            (strike for strike in strikes if strike <= price + epsilon),
            reverse=True,
        )[:2]
    else:
        ordered_strikes = sorted(
            strike for strike in strikes if strike >= price - epsilon
        )[:2]
    if not ordered_strikes:
        return None

    for tier, target_strike in enumerate(ordered_strikes):
        strike_contracts = [
            item for item in contracts
            if abs(float(item["strikePrice"]) - target_strike) <= epsilon
        ]
        validated = [
            candidate
            for item in strike_contracts
            if (candidate := _candidate_from_contract(item, side, config, current=current, validate=True)) is not None
        ]
        if not validated:
            continue
        selected = max(validated, key=lambda item: item.score)
        selection_reason = (
            "nearest ITM/ATM strike"
            if tier == 0
            else "fallback: one strike deeper ITM"
        )
        remaining_reasons = tuple(reason for reason in selected.reasons if reason != "nearest ITM/ATM strike")
        return replace(selected, reasons=(selection_reason, *remaining_reasons))
    return None



def diagnose_option_selection(
    chain: dict[str, Any],
    put_call: str,
    config: dict[str, Any],
    *,
    now: datetime | None = None,
    underlying_price: float | None = None,
) -> tuple[str, ...]:
    """Explain why the required ITM/ATM option could not be selected.

    This is diagnostic-only and does not change candidate selection. It inspects
    the same nearest-strike and one-strike-deeper fallback universe used by
    ``select_option_candidate`` and summarizes the most common blockers.
    """
    side = put_call.upper()
    if side not in {"CALL", "PUT"}:
        raise ValueError("put_call must be CALL or PUT")
    if not isinstance(chain, dict):
        return None
    current = now or datetime.now(timezone.utc)
    current = current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current.astimezone(timezone.utc)
    price = _number(underlying_price)
    if price is None:
        price = _number(chain.get("underlyingPrice"))
    if price is None:
        return ("Underlying price unavailable",)

    allowed_dtes = config.get("allowed_dtes")
    if allowed_dtes is None:
        allowed_dtes = list(range(int(config.get("min_dte", 0)), int(config.get("max_dte", 7)) + 1))
    allowed_dtes = {int(value) for value in allowed_dtes}
    contracts = [
        item
        for item in flatten_option_chain(chain, side)
        if _number(item.get("daysToExpiration")) is not None
        and int(_number(item.get("daysToExpiration"))) in allowed_dtes
        and _number(item.get("strikePrice")) is not None
    ]
    if not contracts:
        return ("No contracts in the allowed DTE window",)

    epsilon = 1e-8
    strikes = sorted({float(item["strikePrice"]) for item in contracts})
    if side == "CALL":
        ordered_strikes = sorted((strike for strike in strikes if strike <= price + epsilon), reverse=True)[:2]
    else:
        ordered_strikes = sorted((strike for strike in strikes if strike >= price - epsilon))[:2]
    if not ordered_strikes:
        return ("No ITM/ATM strike is available",)

    counts: dict[str, int] = {}
    tested = 0
    for target_strike in ordered_strikes:
        for contract in contracts:
            strike = _number(contract.get("strikePrice"))
            if strike is None or abs(strike - target_strike) > epsilon:
                continue
            tested += 1
            blockers = _diagnostic_contract_blockers(contract, config, current=current)
            if not blockers and _candidate_from_contract(contract, side, config, current=current, validate=True) is None:
                blockers = ["candidate score below minimum"]
            for blocker in blockers:
                counts[blocker] = counts.get(blocker, 0) + 1

    if not counts:
        return ("No executable contract passed the configured profile",)
    labels = {
        "invalid bid/ask": "Bid/ask is unavailable or invalid",
        "spread dollars too wide": "Dollar spread is too wide",
        "spread percent too wide": "Percentage spread is too wide",
        "delta outside range": "Delta is outside the configured range",
        "premium outside range": "Premium is outside the configured range",
        "volume too low": "Volume is below the minimum",
        "option quote timestamp missing": "Quote timestamp is missing",
        "option quote stale": "Option quote is stale",
        "DTE outside configured profile": "DTE is outside the profile",
        "missing symbol or strike": "Contract symbol or strike is missing",
        "candidate score below minimum": "Candidate quality score is below minimum",
    }
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    output: list[str] = []
    for blocker, count in ranked[:4]:
        label = labels.get(blocker, blocker.capitalize())
        output.append(f"{label} ({count}/{tested})" if tested > 1 else label)
    return tuple(output)


def _diagnostic_contract_blockers(
    contract: dict[str, Any],
    config: dict[str, Any],
    *,
    current: datetime,
) -> list[str]:
    allowed_dtes = config.get("allowed_dtes")
    if allowed_dtes is None:
        allowed_dtes = list(range(int(config.get("min_dte", 0)), int(config.get("max_dte", 7)) + 1))
    allowed_dtes = [int(item) for item in allowed_dtes]
    min_delta = abs(float(config.get("min_abs_delta", 0.35)))
    max_delta = abs(float(config.get("max_abs_delta", 0.70)))
    min_volume = int(config.get("min_volume", 50))
    max_spread = float(config.get("max_spread_dollars", 0.20))
    max_spread_percent = float(config.get("max_spread_percent", 8.0))
    max_premium = float(config.get("max_premium_dollars", 10.0))
    max_quote_age = int(config.get("max_option_quote_age_seconds", 45))
    require_timestamp = bool(config.get("require_quote_timestamp", False))

    bid = _number(contract.get("bid"))
    ask = _number(contract.get("ask"))
    mark = _number(contract.get("mark"))
    if mark is None and bid is not None and ask is not None:
        mark = (bid + ask) / 2.0
    spread = None if bid is None or ask is None else max(0.0, ask - bid)
    spread_percent = None if spread is None or mark in (None, 0) else 100.0 * spread / mark
    delta_raw = _number(contract.get("delta"))
    delta = None if delta_raw is None else abs(delta_raw)
    dte_value = _number(contract.get("daysToExpiration"))
    dte = -1 if dte_value is None else max(0, int(dte_value))
    volume = _integer(contract.get("totalVolume", contract.get("volume")))
    strike = _number(contract.get("strikePrice"))
    symbol = str(contract.get("symbol", "")).strip()
    quote_timestamp = _timestamp(contract.get("quoteTimeInLong") or contract.get("quoteTime") or contract.get("tradeTimeInLong"))

    blockers: list[str] = []
    if not symbol or strike is None:
        blockers.append("missing symbol or strike")
    if dte not in allowed_dtes:
        blockers.append("DTE outside configured profile")
    if delta is None or not (min_delta <= delta <= max_delta):
        blockers.append("delta outside range")
    if bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
        blockers.append("invalid bid/ask")
    if spread is None or spread > max_spread:
        blockers.append("spread dollars too wide")
    if spread_percent is None or spread_percent > max_spread_percent:
        blockers.append("spread percent too wide")
    if mark is None or mark <= 0 or mark > max_premium:
        blockers.append("premium outside range")
    if volume < min_volume:
        blockers.append("volume too low")
    if require_timestamp and quote_timestamp is None:
        blockers.append("option quote timestamp missing")
    if quote_timestamp is not None:
        quote_age = (current - quote_timestamp).total_seconds()
        if quote_age < -5 or quote_age > max_quote_age:
            blockers.append("option quote stale")
    return blockers

def find_option_quote(
    chain: dict[str, Any],
    symbol: str,
    *,
    now: datetime | None = None,
    config: dict[str, Any] | None = None,
) -> OptionCandidate | None:
    """Return a fresh, executable bid/ask for a specific held contract."""
    current = now or datetime.now(timezone.utc)
    current = current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current.astimezone(timezone.utc)
    quote_config = dict(config or {})
    quote_config.setdefault("max_option_quote_age_seconds", 90)
    quote_config.setdefault("require_quote_timestamp", True)
    for side in ("CALL", "PUT"):
        for contract in flatten_option_chain(chain, side):
            if str(contract.get("symbol", "")).strip() == symbol:
                return _candidate_from_contract(
                    contract,
                    side,
                    quote_config,
                    current=current,
                    validate=False,
                )
    return None
