from datetime import datetime, timezone

from lmc_agent_trader.data.options import diagnose_option_selection, find_option_quote, select_option_candidate


NOW = datetime.now(timezone.utc)
TS = int(NOW.timestamp() * 1000)
CONFIG = {
    "allowed_dtes": [0],
    "preferred_dte": 0,
    "target_delta": 0.5,
    "min_abs_delta": 0.35,
    "max_abs_delta": 0.7,
    "min_volume": 50,
    "max_spread_dollars": 0.2,
    "max_spread_percent": 8.0,
    "max_premium_dollars": 10.0,
    "require_quote_timestamp": True,
    "max_option_quote_age_seconds": 60,
    "minimum_candidate_score": 0,
}


def contract(symbol: str, side: str, strike: float, *, bid: float = 2.0, ask: float = 2.05):
    return {
        "symbol": symbol,
        "description": symbol,
        "strikePrice": strike,
        "daysToExpiration": 0,
        "delta": 0.50 if side == "CALL" else -0.50,
        "bid": bid,
        "ask": ask,
        "mark": (bid + ask) / 2,
        "totalVolume": 5000,
        "openInterest": 5000,
        "quoteTimeInLong": TS,
    }


def chain(price: float = 711.0):
    return {
        "underlyingPrice": price,
        "callExpDateMap": {"2026-08-04:0": {
            "710.0": [contract("C710", "CALL", 710)],
            "711.0": [contract("C711", "CALL", 711)],
            "712.0": [contract("C712", "CALL", 712)],
        }},
        "putExpDateMap": {"2026-08-04:0": {
            "710.0": [contract("P710", "PUT", 710)],
            "711.0": [contract("P711", "PUT", 711)],
            "712.0": [contract("P712", "PUT", 712)],
        }},
    }


def test_exact_strike_is_allowed_for_both_sides():
    payload = chain(711.0)
    call = select_option_candidate(payload, "CALL", CONFIG, now=NOW, underlying_price=711.0)
    put = select_option_candidate(payload, "PUT", CONFIG, now=NOW, underlying_price=711.0)
    assert call is not None and call.symbol == "C711"
    assert put is not None and put.symbol == "P711"


def test_nearest_itm_or_atm_rule_between_strikes():
    payload = chain(711.25)
    call = select_option_candidate(payload, "CALL", CONFIG, now=NOW, underlying_price=711.25)
    put = select_option_candidate(payload, "PUT", CONFIG, now=NOW, underlying_price=711.25)
    assert call is not None and call.strike == 711
    assert put is not None and put.strike == 712


def test_required_strike_failure_uses_one_strike_deeper_itm_fallback():
    payload = chain(711.25)
    payload["callExpDateMap"]["2026-08-04:0"]["711.0"][0]["ask"] = 2.80
    selected = select_option_candidate(payload, "CALL", CONFIG, now=NOW, underlying_price=711.25)
    assert selected is not None
    assert selected.symbol == "C710"
    assert selected.reasons[0] == "fallback: one strike deeper ITM"


def test_put_uses_one_strike_deeper_itm_fallback():
    payload = chain(710.75)
    payload["putExpDateMap"]["2026-08-04:0"]["711.0"][0]["ask"] = 2.80
    selected = select_option_candidate(payload, "PUT", CONFIG, now=NOW, underlying_price=710.75)
    assert selected is not None
    assert selected.symbol == "P712"
    assert selected.reasons[0] == "fallback: one strike deeper ITM"


def test_if_nearest_and_one_fallback_fail_trade_is_skipped():
    payload = chain(711.25)
    payload["callExpDateMap"]["2026-08-04:0"]["711.0"][0]["ask"] = 2.80
    payload["callExpDateMap"]["2026-08-04:0"]["710.0"][0]["ask"] = 2.80
    assert select_option_candidate(payload, "CALL", CONFIG, now=NOW, underlying_price=711.25) is None


def test_open_interest_does_not_block_or_reduce_liquidity_score():
    payload = chain(711.0)
    payload["callExpDateMap"]["2026-08-04:0"]["711.0"][0]["openInterest"] = 0
    selected = select_option_candidate(payload, "CALL", CONFIG, now=NOW, underlying_price=711.0)
    assert selected is not None
    assert selected.symbol == "C711"
    assert selected.open_interest == 0


def test_wide_spread_uses_fallback_and_rejects_when_both_are_wide():
    payload = chain(711.0)
    payload["putExpDateMap"]["2026-08-04:0"]["711.0"][0]["ask"] = 2.50
    selected = select_option_candidate(payload, "PUT", CONFIG, now=NOW, underlying_price=711.0)
    assert selected is not None and selected.symbol == "P712"
    payload["putExpDateMap"]["2026-08-04:0"]["712.0"][0]["ask"] = 2.50
    assert select_option_candidate(payload, "PUT", CONFIG, now=NOW, underlying_price=711.0) is None


def test_score_breakdown_and_debit_are_exposed():
    selected = select_option_candidate(chain(), "CALL", CONFIG, now=NOW, underlying_price=711.0)
    assert selected is not None
    assert selected.estimated_debit == 205.0
    assert dict(selected.score_components).keys() == {"Delta", "Spread", "Liquidity", "DTE"}


def test_finds_specific_held_contract_quote():
    selected = find_option_quote(chain(), "P712", now=NOW, config=CONFIG)
    assert selected is not None
    assert selected.symbol == "P712"
    assert selected.bid == 2.0


def test_diagnostics_explain_rejected_required_strikes():
    payload = chain(711.25)
    for strike in ("711.0", "710.0"):
        payload["callExpDateMap"]["2026-08-04:0"][strike][0]["ask"] = 2.80
    reasons = diagnose_option_selection(payload, "CALL", CONFIG, now=NOW, underlying_price=711.25)
    assert any("Dollar spread is too wide" in reason for reason in reasons)
    assert any("Percentage spread is too wide" in reason for reason in reasons)


def test_diagnostics_report_missing_underlying_price():
    payload = chain(711.0)
    payload.pop("underlyingPrice")
    assert diagnose_option_selection(payload, "PUT", CONFIG, now=NOW) == ("Underlying price unavailable",)
