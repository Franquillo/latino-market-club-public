from lmc_agent_trader.broker import MockBroker
from lmc_agent_trader.data import MarketDataEngine


RISK = {"max_quote_age_seconds": 15}
DATA = {
    "primary_symbol": "QQQ",
    "spx_proxy_symbol": "SPY",
    "vix_quote_symbols": ["$VIX", "VIX"],
    "one_minute_lookback_days": 5,
    "five_minute_lookback_days": 10,
    "include_extended_hours": False,
    "minimum_candles": 20,
    "max_one_minute_candle_age_seconds": 180,
    "max_five_minute_candle_age_seconds": 600,
    "max_price_deviation_percent": 0.5,
}
OPTIONS = {
    "strike_count": 12,
    "min_dte": 0,
    "max_dte": 7,
    "target_delta": 0.5,
    "min_abs_delta": 0.35,
    "max_abs_delta": 0.7,
    "min_volume": 50,
    "max_spread_dollars": 0.2,
    "max_premium_dollars": 10.0,
}


def test_mock_market_snapshot_passes_data_gate():
    snapshot = MarketDataEngine(MockBroker(), RISK, DATA, OPTIONS).collect()
    assert snapshot.qqq_quote.symbol == "QQQ"
    assert snapshot.option_contract_count == 10
    assert snapshot.call_candidate is not None
    assert snapshot.put_candidate is not None
    assert snapshot.ready_for_analysis
