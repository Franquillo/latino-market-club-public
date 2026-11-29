from datetime import datetime, timezone

from lmc_agent_trader.data.gex import calculate_gex_snapshot


def _contract(symbol, strike, gamma, oi, dte=0, volatility=25.0):
    return {
        'symbol': symbol,
        'strikePrice': strike,
        'gamma': gamma,
        'openInterest': oi,
        'daysToExpiration': dte,
        'volatility': volatility,
    }


def test_calculates_net_gex_walls_and_dominant_strike():
    chain = {
        'callExpDateMap': {
            '2026-08-04:0': {
                '100.0': [_contract('C100', 100, 0.02, 1000)],
                '102.0': [_contract('C102', 102, 0.03, 3000)],
            }
        },
        'putExpDateMap': {
            '2026-08-04:0': {
                '98.0': [_contract('P98', 98, 0.04, 4000)],
                '100.0': [_contract('P100', 100, 0.01, 500)],
            }
        },
    }
    gex = calculate_gex_snapshot(
        chain,
        underlying_price=100.0,
        config={'maximum_dte': 7, 'minimum_open_interest': 1, 'neutral_band_dollars': 1},
        as_of=datetime(2026, 8, 4, tzinfo=timezone.utc),
    )
    assert gex is not None
    assert gex.call_wall == 102.0
    assert gex.put_wall == 98.0
    assert gex.dominant_gamma_strike == 98.0
    assert gex.net_gex < 0
    assert gex.regime == 'NEGATIVE'
    assert gex.contracts_used == 4


def test_returns_none_without_gamma_open_interest_data():
    chain = {
        'callExpDateMap': {'2026-08-04:0': {'100.0': [{'symbol': 'C100', 'strikePrice': 100, 'openInterest': 1000}]}},
        'putExpDateMap': {},
    }
    assert calculate_gex_snapshot(chain, underlying_price=100.0) is None


def test_advanced_gex_metrics_and_heatmap_are_populated():
    chain = {
        'callExpDateMap': {
            '2026-08-04:0': {
                '100.0': [_contract('C100', 100, 0.04, 3000, volatility=22.0)],
                '102.0': [_contract('C102', 102, 0.03, 5000, volatility=24.0)],
            },
            '2026-08-07:3': {
                '105.0': [_contract('C105', 105, 0.02, 2500, dte=3, volatility=28.0)],
            },
        },
        'putExpDateMap': {
            '2026-08-04:0': {
                '98.0': [_contract('P98', 98, 0.05, 5500, volatility=25.0)],
                '100.0': [_contract('P100', 100, 0.04, 2500, volatility=23.0)],
            },
            '2026-08-07:3': {
                '95.0': [_contract('P95', 95, 0.02, 1500, dte=3, volatility=30.0)],
            },
        },
    }
    gex = calculate_gex_snapshot(
        chain,
        underlying_price=100.0,
        config={
            'maximum_dte': 7,
            'minimum_open_interest': 1,
            'neutral_band_dollars': 1,
            'minimum_iv_coverage_for_zero_gamma_percent': 40,
        },
        as_of=datetime(2026, 8, 4, 14, 0, tzinfo=timezone.utc),
    )
    assert gex is not None
    assert gex.heatmap
    assert gex.call_wall_strength >= 50
    assert gex.put_wall_strength >= 50
    assert 0 <= gex.dealer_pressure_score <= 100
    assert 0 <= gex.confidence_score <= 100
    assert gex.expirations_used == 2
    assert gex.gamma_slope is not None
