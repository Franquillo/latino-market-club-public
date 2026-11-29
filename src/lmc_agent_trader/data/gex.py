from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..models import GexHeatmapCell, GexLevel, GexSnapshot
from .options import flatten_option_chain

ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class _GexContract:
    side: str
    sign: float
    strike: float
    dte: int
    expiration_date: str
    gamma: float
    open_interest: int
    volatility: float | None


def calculate_gex_snapshot(
    chain: dict[str, Any],
    *,
    underlying_price: float,
    config: dict[str, Any] | None = None,
    as_of: datetime | None = None,
) -> GexSnapshot | None:
    """Calculate a transparent open-interest gamma-exposure model.

    Current-strike exposure uses Schwab's reported gamma. Calls are assigned a
    positive sign and puts a negative sign. This is a positioning convention,
    not observed dealer inventory. The modeled zero-gamma level reprices gamma
    across a spot grid using each contract's IV and rescales the model to the
    reported current gamma, which keeps the curve anchored to live Greeks.
    """
    cfg = config or {}
    spot = _number(underlying_price)
    if spot is None or spot <= 0:
        return None

    current = as_of or datetime.now(timezone.utc)
    current = current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current.astimezone(timezone.utc)
    min_oi = int(cfg.get("minimum_open_interest", 1))
    max_dte = int(cfg.get("maximum_dte", 7))
    neutral_band = float(cfg.get("neutral_band_dollars", 5_000_000.0))
    multiplier = float(cfg.get("contract_multiplier", 100.0))
    move_fraction = float(cfg.get("move_fraction", 0.01))

    raw_contracts = [*flatten_option_chain(chain, "CALL"), *flatten_option_chain(chain, "PUT")]
    eligible_count = 0
    gamma_count = 0
    iv_count = 0
    contracts: list[_GexContract] = []
    strike_aggregates: dict[float, dict[str, float]] = defaultdict(
        lambda: {"call_gex": 0.0, "put_gex": 0.0, "call_oi": 0.0, "put_oi": 0.0}
    )
    expiry_aggregates: dict[tuple[str, int, float], dict[str, float]] = defaultdict(
        lambda: {"call_gex": 0.0, "put_gex": 0.0}
    )

    for contract in raw_contracts:
        side = str(contract.get("putCall", "")).upper()
        oi = _integer(contract.get("openInterest"))
        strike = _number(contract.get("strikePrice"))
        dte = _integer(contract.get("daysToExpiration"))
        if side not in {"CALL", "PUT"} or strike is None or oi < min_oi or dte > max_dte:
            continue
        eligible_count += 1
        gamma = _number(contract.get("gamma"))
        if gamma is None or gamma <= 0:
            continue
        gamma_count += 1
        volatility = _normalize_volatility(contract.get("volatility") or contract.get("theoreticalVolatility"))
        if volatility is not None:
            iv_count += 1
        expiration = str(contract.get("expirationDateText", ""))
        sign = 1.0 if side == "CALL" else -1.0
        exposure = sign * gamma * oi * multiplier * spot * spot * move_fraction
        row = strike_aggregates[float(strike)]
        if side == "CALL":
            row["call_gex"] += exposure
            row["call_oi"] += oi
        else:
            row["put_gex"] += exposure
            row["put_oi"] += oi
        expiry_row = expiry_aggregates[(expiration, dte, float(strike))]
        if side == "CALL":
            expiry_row["call_gex"] += exposure
        else:
            expiry_row["put_gex"] += exposure
        contracts.append(
            _GexContract(
                side=side,
                sign=sign,
                strike=float(strike),
                dte=dte,
                expiration_date=expiration,
                gamma=float(gamma),
                open_interest=oi,
                volatility=volatility,
            )
        )

    if not contracts or not strike_aggregates:
        return None

    levels: list[GexLevel] = []
    for strike in sorted(strike_aggregates):
        row = strike_aggregates[strike]
        call_gex = float(row["call_gex"])
        put_gex = float(row["put_gex"])
        levels.append(
            GexLevel(
                strike=strike,
                call_gex=call_gex,
                put_gex=put_gex,
                net_gex=call_gex + put_gex,
                call_open_interest=int(row["call_oi"]),
                put_open_interest=int(row["put_oi"]),
            )
        )

    heatmap = tuple(
        GexHeatmapCell(
            expiration_date=expiration,
            days_to_expiration=dte,
            strike=strike,
            call_gex=float(values["call_gex"]),
            put_gex=float(values["put_gex"]),
            net_gex=float(values["call_gex"] + values["put_gex"]),
        )
        for (expiration, dte, strike), values in sorted(
            expiry_aggregates.items(), key=lambda item: (item[0][1], item[0][0], item[0][2])
        )
    )

    total_call = sum(level.call_gex for level in levels)
    total_put = sum(level.put_gex for level in levels)
    total_net = total_call + total_put
    if total_net > neutral_band:
        regime = "POSITIVE"
    elif total_net < -neutral_band:
        regime = "NEGATIVE"
    else:
        regime = "NEUTRAL"

    call_levels = [level for level in levels if level.call_gex > 0]
    put_levels = [level for level in levels if level.put_gex < 0]
    call_wall_level = None if not call_levels else max(call_levels, key=lambda level: level.call_gex)
    put_wall_level = None if not put_levels else min(put_levels, key=lambda level: level.put_gex)
    call_wall = None if call_wall_level is None else call_wall_level.strike
    put_wall = None if put_wall_level is None else put_wall_level.strike
    dominant = max(levels, key=lambda level: abs(level.net_gex)).strike
    local_flip = _nearest_local_flip(levels, spot)
    zero_gamma, gamma_slope = _modeled_zero_gamma(
        contracts,
        spot=spot,
        current=current,
        multiplier=multiplier,
        move_fraction=move_fraction,
        config=cfg,
    )
    call_strength = _wall_strength([level.call_gex for level in call_levels])
    put_strength = _wall_strength([abs(level.put_gex) for level in put_levels])
    gross = abs(total_call) + abs(total_put)
    pressure_score = 50.0 if gross <= 0 else _clamp(50.0 + 50.0 * total_net / gross, 0.0, 100.0)
    pressure_label = "STABILIZING" if pressure_score >= 60 else "AMPLIFYING" if pressure_score <= 40 else "MIXED"
    magnet = _magnet_strike(levels, spot, regime)

    gamma_coverage = 100.0 * gamma_count / max(1, eligible_count)
    iv_coverage = 100.0 * iv_count / max(1, gamma_count)
    expirations_used = len({contract.expiration_date for contract in contracts})
    span_low = min(contract.strike for contract in contracts)
    span_high = max(contract.strike for contract in contracts)
    span_ratio = (span_high - span_low) / spot
    confidence = (
        0.30 * gamma_coverage
        + 0.25 * iv_coverage
        + 15.0 * min(1.0, expirations_used / 4.0)
        + 15.0 * min(1.0, span_ratio / 0.10)
        + 15.0 * min(1.0, len(contracts) / 300.0)
    )
    confidence = _clamp(confidence, 0.0, 100.0)
    confidence_label = "HIGH" if confidence >= 80 else "MEDIUM" if confidence >= 60 else "LOW"

    return GexSnapshot(
        as_of=current,
        underlying_price=spot,
        net_gex=total_net,
        call_gex=total_call,
        put_gex=total_put,
        regime=regime,
        call_wall=call_wall,
        put_wall=put_wall,
        dominant_gamma_strike=dominant,
        local_flip_strike=local_flip,
        contracts_used=len(contracts),
        levels=tuple(levels),
        modeled_zero_gamma=zero_gamma,
        gamma_slope=gamma_slope,
        call_wall_strength=call_strength,
        put_wall_strength=put_strength,
        magnet_strike=magnet,
        dealer_pressure_score=round(pressure_score, 1),
        dealer_pressure_label=pressure_label,
        confidence_score=round(confidence, 1),
        confidence_label=confidence_label,
        gamma_coverage_percent=round(gamma_coverage, 1),
        iv_coverage_percent=round(iv_coverage, 1),
        expirations_used=expirations_used,
        strike_span_low=span_low,
        strike_span_high=span_high,
        heatmap=heatmap,
        maximum_dte=max_dte,
    )


def wall_status(
    *,
    side: str,
    wall: float | None,
    price: float,
    completed_close: float,
    candle_high: float | None,
    candle_low: float | None,
    atr: float,
    buffer_multiple: float = 0.10,
) -> str:
    if wall is None:
        return "UNAVAILABLE"
    buffer = max(0.01, atr * buffer_multiple)
    side = side.upper()
    if side == "CALL":
        if completed_close >= wall + buffer:
            return "BROKEN"
        if candle_high is not None and candle_high >= wall and completed_close < wall - buffer:
            return "REJECTED"
        if abs(price - wall) <= buffer or (price >= wall - buffer and price <= wall + buffer):
            return "TESTING"
        return "OVERHEAD" if price < wall else "INTRABAR ABOVE"
    if completed_close <= wall - buffer:
        return "BROKEN"
    if candle_low is not None and candle_low <= wall and completed_close > wall + buffer:
        return "REJECTED"
    if abs(price - wall) <= buffer or (price >= wall - buffer and price <= wall + buffer):
        return "TESTING"
    return "BELOW" if price > wall else "INTRABAR BELOW"


def breakout_pressure_score(
    *,
    direction: str,
    decision_score: float,
    status: str,
    regime: str,
    adx: float | None,
    relative_volume: float | None,
) -> float:
    """Return a transparent, non-calibrated 0-100 breakout pressure score."""
    score = 0.70 * decision_score
    status_points = {
        "BROKEN": 18.0,
        "TESTING": 8.0,
        "INTRABAR ABOVE": 10.0,
        "INTRABAR BELOW": 10.0,
        "OVERHEAD": 3.0,
        "BELOW": 3.0,
        "REJECTED": -10.0,
        "UNAVAILABLE": 0.0,
    }
    score += status_points.get(status, 0.0)
    if regime == "NEGATIVE":
        score += 6.0
    elif regime == "POSITIVE" and status != "BROKEN":
        score -= 3.0
    if adx is not None:
        score += 5.0 if adx >= 25 else 2.0 if adx >= 20 else 0.0
    if relative_volume is not None:
        score += 4.0 if relative_volume >= 1.0 else 2.0 if relative_volume >= 0.7 else 0.0
    return round(_clamp(score, 0.0, 100.0), 1)


def _modeled_zero_gamma(
    contracts: list[_GexContract],
    *,
    spot: float,
    current: datetime,
    multiplier: float,
    move_fraction: float,
    config: dict[str, Any],
) -> tuple[float | None, float | None]:
    usable = [contract for contract in contracts if contract.volatility is not None and contract.volatility > 0]
    minimum_coverage = float(config.get("minimum_iv_coverage_for_zero_gamma_percent", 50.0))
    if 100.0 * len(usable) / max(1, len(contracts)) < minimum_coverage:
        return None, None
    rate = float(config.get("risk_free_rate", 0.04))
    dividend = float(config.get("dividend_yield", 0.006))
    grid_percent = float(config.get("zero_gamma_grid_percent", 0.12))
    step = max(0.05, float(config.get("zero_gamma_step_dollars", 0.25)))
    low = max(1.0, spot * (1.0 - grid_percent))
    high = spot * (1.0 + grid_percent)
    count = int((high - low) / step) + 1
    spots = [low + index * step for index in range(count + 1)]
    values = [
        _modeled_net_gex(
            usable,
            candidate_spot=value,
            anchor_spot=spot,
            current=current,
            multiplier=multiplier,
            move_fraction=move_fraction,
            rate=rate,
            dividend=dividend,
        )
        for value in spots
    ]
    crossings: list[float] = []
    for left_spot, right_spot, left_value, right_value in zip(spots, spots[1:], values, values[1:]):
        if left_value == 0:
            crossings.append(left_spot)
        elif left_value * right_value < 0:
            fraction = abs(left_value) / max(abs(left_value) + abs(right_value), 1e-12)
            crossings.append(left_spot + fraction * (right_spot - left_spot))
    zero = None if not crossings else min(crossings, key=lambda value: abs(value - spot))
    one_dollar = float(config.get("gamma_slope_step_dollars", 1.0))
    below = _modeled_net_gex(usable, candidate_spot=max(1.0, spot - one_dollar), anchor_spot=spot, current=current, multiplier=multiplier, move_fraction=move_fraction, rate=rate, dividend=dividend)
    above = _modeled_net_gex(usable, candidate_spot=spot + one_dollar, anchor_spot=spot, current=current, multiplier=multiplier, move_fraction=move_fraction, rate=rate, dividend=dividend)
    slope = (above - below) / (2.0 * one_dollar)
    return (None if zero is None else round(zero, 2), slope)


def _modeled_net_gex(
    contracts: list[_GexContract],
    *,
    candidate_spot: float,
    anchor_spot: float,
    current: datetime,
    multiplier: float,
    move_fraction: float,
    rate: float,
    dividend: float,
) -> float:
    total = 0.0
    for contract in contracts:
        assert contract.volatility is not None
        t = _time_to_expiration(contract.expiration_date, contract.dte, current)
        anchor_gamma = _bs_gamma(anchor_spot, contract.strike, t, contract.volatility, rate, dividend)
        candidate_gamma = _bs_gamma(candidate_spot, contract.strike, t, contract.volatility, rate, dividend)
        if anchor_gamma <= 0 or candidate_gamma <= 0:
            continue
        scale = contract.gamma / anchor_gamma
        gamma = candidate_gamma * scale
        total += contract.sign * gamma * contract.open_interest * multiplier * candidate_spot * candidate_spot * move_fraction
    return total


def _time_to_expiration(expiration_text: str, dte: int, current: datetime) -> float:
    try:
        expiry_date = datetime.strptime(expiration_text, "%Y-%m-%d").date()
        expiry = datetime.combine(expiry_date, time(16, 0), tzinfo=ET).astimezone(timezone.utc)
        seconds = max(60.0, (expiry - current).total_seconds())
    except ValueError:
        seconds = max(60.0, (max(dte, 0) + 0.5) * 86_400.0)
    return seconds / (365.0 * 86_400.0)


def _bs_gamma(spot: float, strike: float, t: float, volatility: float, rate: float, dividend: float) -> float:
    if spot <= 0 or strike <= 0 or t <= 0 or volatility <= 0:
        return 0.0
    root_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate - dividend + 0.5 * volatility * volatility) * t) / (volatility * root_t)
    density = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    return math.exp(-dividend * t) * density / (spot * volatility * root_t)


def _wall_strength(values: list[float]) -> float:
    clean = sorted((abs(value) for value in values if value != 0), reverse=True)
    if not clean:
        return 0.0
    strongest = clean[0]
    second = clean[1] if len(clean) > 1 else 0.0
    top_five = sum(clean[:5])
    dominance = 1.0 if second <= 0 else min(1.0, max(0.0, strongest / second - 1.0))
    share = strongest / max(top_five, strongest)
    return round(_clamp(50.0 + 30.0 * dominance + 20.0 * min(1.0, share / 0.50), 0.0, 100.0), 1)


def _magnet_strike(levels: list[GexLevel], spot: float, regime: str) -> float | None:
    candidates = [level for level in levels if (level.net_gex > 0 if regime == "POSITIVE" else True)]
    if not candidates:
        return None
    distance_scale = max(1.0, spot * 0.005)
    return max(candidates, key=lambda level: abs(level.net_gex) / (1.0 + abs(level.strike - spot) / distance_scale)).strike


def _nearest_local_flip(levels: list[GexLevel], spot: float) -> float | None:
    candidates: list[float] = []
    for left, right in zip(levels, levels[1:]):
        if left.net_gex == 0:
            candidates.append(left.strike)
        elif right.net_gex == 0:
            candidates.append(right.strike)
        elif left.net_gex * right.net_gex < 0:
            fraction = abs(left.net_gex) / max(abs(left.net_gex) + abs(right.net_gex), 1e-12)
            candidates.append(left.strike + fraction * (right.strike - left.strike))
    return None if not candidates else min(candidates, key=lambda strike: abs(strike - spot))


def _normalize_volatility(value: Any) -> float | None:
    parsed = _number(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed / 100.0 if parsed > 3.0 else parsed


def _number(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _integer(value: Any) -> int:
    parsed = _number(value)
    return 0 if parsed is None else max(0, int(parsed))


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))
