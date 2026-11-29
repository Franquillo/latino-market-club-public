from __future__ import annotations

from lmc_agent_trader.realtime.overlay import patch_option_chain_quote


def test_stream_quote_patches_selected_option_chain_contract() -> None:
    chain = {
        "callExpDateMap": {
            "2026-08-06:0": {"716.0": [{"symbol": "QQQ   260806C00716000", "bid": 1.0, "ask": 1.1}]}
        },
        "putExpDateMap": {},
    }
    patched = patch_option_chain_quote(chain, "QQQ   260806C00716000", {
        "bid": 1.25, "ask": 1.31, "last": 1.29, "mark": 1.28,
        "quote_time_ms": 1_786_000_000_000,
    })
    item = patched["callExpDateMap"]["2026-08-06:0"]["716.0"][0]
    assert item["bid"] == 1.25
    assert item["askPrice"] == 1.31
    assert item["mark"] == 1.28
    assert item["quoteTimeInLong"] == 1_786_000_000_000
    assert chain["callExpDateMap"]["2026-08-06:0"]["716.0"][0]["bid"] == 1.0


def test_stream_quote_adds_recently_closed_occ_contract_missing_from_rest_chain() -> None:
    symbol = "QQQ   260807C00720000"
    timestamp = 1_786_112_400_000
    patched = patch_option_chain_quote(
        {"callExpDateMap": {}, "putExpDateMap": {}},
        symbol,
        {"bid": 2.40, "ask": 2.45, "mark": 2.425, "quote_time_ms": timestamp},
    )
    item = patched["callExpDateMap"]["2026-08-07:0"]["720"][0]
    assert item["symbol"] == symbol
    assert item["strikePrice"] == 720.0
    assert item["bid"] == 2.40
    assert item["ask"] == 2.45
    assert item["quoteTimeInLong"] == timestamp


def test_realtime_subscription_keeps_closed_contract_for_post_exit_evidence() -> None:
    import asyncio
    from types import SimpleNamespace

    from lmc_agent_trader.realtime.service import RealtimeTradingService

    class Fields:
        SYMBOL = "symbol"
        BID_PRICE = "bid"
        ASK_PRICE = "ask"

    class Stream:
        LevelOneOptionFields = Fields

        def __init__(self):
            self.subscribed = []

        async def level_one_option_subs(self, symbols, fields):
            self.subscribed.extend(symbols)

        async def level_one_option_add(self, symbols, fields):
            self.subscribed.extend(symbols)

        async def level_one_option_unsubs(self, symbols):
            pass

    class DatabaseStub:
        def open_shadow_symbols(self):
            return set()

        def get_open_paper_trade(self):
            return None

        def post_exit_option_symbols_to_monitor(self, **kwargs):
            return {"QQQ   260807C00720000"}

    service = object.__new__(RealtimeTradingService)
    service._stream = Stream()
    service._base_snapshot = SimpleNamespace(
        call_candidate=SimpleNamespace(symbol="QQQ   260807C00721000"),
        put_candidate=None,
    )
    service._subscribed_options = set()
    service.database = DatabaseStub()
    service.simulation_config = {
        "post_exit_quote_capture_enabled": True,
        "post_exit_quote_horizons_minutes": [5, 10, 15],
        "post_exit_quote_capture_tolerance_seconds": 90,
    }

    asyncio.run(service._sync_option_subscriptions())
    assert service._subscribed_options == {
        "QQQ   260807C00721000",
        "QQQ   260807C00720000",
    }
    assert set(service._stream.subscribed) == service._subscribed_options


def test_stream_patch_uses_fresh_receipt_when_change_delivery_keeps_old_exchange_timestamp() -> None:
    chain = {
        "callExpDateMap": {
            "2026-08-10:0": {"720.0": [{"symbol": "QQQ   260810C00720000", "bid": 1.0, "ask": 1.1}]}
        },
        "putExpDateMap": {},
    }
    patched = patch_option_chain_quote(chain, "QQQ   260810C00720000", {
        "bid": 1.20,
        "ask": 1.25,
        "quote_time_ms": 1_000,
        "receipt_time_ms": 1_786_390_000_000,
    })
    item = patched["callExpDateMap"]["2026-08-10:0"]["720.0"][0]
    assert item["quoteTimeInLong"] == 1_786_390_000_000
