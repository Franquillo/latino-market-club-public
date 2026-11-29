from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from ..models import QuoteSnapshot


class MockBroker:
    """Safe local provider used before Schwab OAuth is connected."""

    def healthcheck(self) -> dict[str, Any]:
        return {"ok": True, "provider": "mock", "message": "Mock provider active"}

    def get_quote(self, symbol: str) -> QuoteSnapshot:
        prices = {"QQQ": 582.15, "SPY": 650.20, "DIA": 455.10, "IWM": 235.40, "$VIX": 16.25, "VIX": 16.25}
        price = prices.get(symbol.upper(), 100.0)
        previous = price * (0.995 if symbol.upper() != "$VIX" else 1.01)
        return QuoteSnapshot(
            symbol=symbol.upper(),
            price=price,
            bid=price - 0.01,
            ask=price + 0.01,
            timestamp=datetime.now(timezone.utc),
            previous_close=previous,
            net_change_percent=100.0 * (price / previous - 1.0),
            open_price=previous,
            day_high=price + 0.5,
            day_low=price - 0.5,
            raw={"source": "mock"},
        )

    def get_account_numbers(self) -> list[dict[str, Any]]:
        return [{"accountNumber": "MOCK-****1234", "hashValue": "mock-hash"}]

    def get_accounts(self, include_positions: bool = True) -> list[dict[str, Any]]:
        account: dict[str, Any] = {
            "securitiesAccount": {
                "type": "CASH",
                "currentBalances": {
                    "cashBalance": 10000.0,
                    "liquidationValue": 10000.0,
                },
            }
        }
        if include_positions:
            account["securitiesAccount"]["positions"] = []
        return [account]

    def get_option_chain(
        self, symbol: str, strike_count: int = 10
    ) -> dict[str, Any]:
        expiration = datetime.now(timezone.utc).date().isoformat()
        underlying = 582.15
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        call_map: dict[str, list[dict[str, Any]]] = {}
        put_map: dict[str, list[dict[str, Any]]] = {}
        for strike in (580.0, 581.0, 582.0, 583.0, 584.0):
            distance = strike - underlying
            call_mark = max(0.65, 2.10 - 0.48 * distance)
            put_mark = max(0.65, 2.10 + 0.48 * distance)
            call_bid, call_ask = round(call_mark - 0.04, 2), round(call_mark + 0.04, 2)
            put_bid, put_ask = round(put_mark - 0.04, 2), round(put_mark + 0.04, 2)
            call_map[f"{strike:.1f}"] = [{
                "putCall": "CALL", "symbol": f"{symbol.upper()} MOCK C {strike:.0f}",
                "description": f"Mock QQQ {strike:.0f} call", "strikePrice": strike,
                "daysToExpiration": 0, "delta": max(0.40, min(0.62, 0.51 - distance * 0.08)),
                "bid": call_bid, "ask": call_ask, "mark": round(call_mark, 2),
                "totalVolume": 3000, "openInterest": 7000, "quoteTimeInLong": now_ms,
            }]
            put_map[f"{strike:.1f}"] = [{
                "putCall": "PUT", "symbol": f"{symbol.upper()} MOCK P {strike:.0f}",
                "description": f"Mock QQQ {strike:.0f} put", "strikePrice": strike,
                "daysToExpiration": 0, "delta": -max(0.40, min(0.62, 0.49 + distance * 0.08)),
                "bid": put_bid, "ask": put_ask, "mark": round(put_mark, 2),
                "totalVolume": 2800, "openInterest": 6800, "quoteTimeInLong": now_ms,
            }]
        return {
            "symbol": symbol.upper(), "status": "SUCCESS",
            "underlyingPrice": underlying, "numberOfContracts": 10,
            "callExpDateMap": {f"{expiration}:0": call_map},
            "putExpDateMap": {f"{expiration}:0": put_map},
        }

    def get_price_history(
        self,
        symbol: str,
        *,
        frequency_minutes: int = 1,
        lookback_days: int = 5,
        extended_hours: bool = False,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        base_prices = {"QQQ": 580.0, "SPY": 648.0, "DIA": 453.0, "IWM": 233.0}
        base = base_prices.get(symbol.upper(), 100.0)
        candles: list[dict[str, Any]] = []
        # Generate deterministic weekday sessions so higher-timeframe resampling
        # has the same shape as live regular-session data.
        session_dates = []
        cursor = now.date()
        while len(session_dates) < max(5, lookback_days):
            if cursor.weekday() < 5:
                session_dates.append(cursor)
            cursor -= timedelta(days=1)
        session_dates.reverse()
        index = 0
        for session_date in session_dates:
            start = datetime(session_date.year, session_date.month, session_date.day, 13, 30, tzinfo=timezone.utc)
            total_minutes = 720 if extended_hours else 390
            first_offset = -330 if extended_hours else 0
            for offset in range(first_offset, total_minutes, frequency_minutes):
                timestamp = start + timedelta(minutes=offset)
                if timestamp > now:
                    continue
                drift = index * 0.0004
                wave = math.sin(index / 11.0) * 0.18
                close = base + drift + wave
                open_price = close - 0.04
                candles.append({
                    "datetime": int(timestamp.timestamp() * 1000),
                    "open": round(open_price, 4),
                    "high": round(max(open_price, close) + 0.09, 4),
                    "low": round(min(open_price, close) - 0.08, 4),
                    "close": round(close, 4),
                    "volume": 100000 + (index % 20) * 5000,
                })
                index += 1
        return {
            "symbol": symbol.upper(),
            "empty": False,
            "candles": candles,
            "previousClose": base - 0.5,
        }

    def get_daily_price_history(
        self,
        symbol: str,
        *,
        lookback_days: int = 900,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).replace(hour=20, minute=0, second=0, microsecond=0)
        base_prices = {"QQQ": 495.0, "SPY": 563.0, "DIA": 397.0, "IWM": 188.0}
        base = base_prices.get(symbol.upper(), 100.0)
        candles: list[dict[str, Any]] = []
        cursor = now - timedelta(days=max(260, lookback_days))
        index = 0
        while cursor <= now:
            if cursor.weekday() < 5:
                trend = index * 0.11
                cycle = math.sin(index / 17.0) * 3.2 + math.sin(index / 55.0) * 6.5
                close = base + trend + cycle
                open_price = close - math.sin(index / 5.0) * 0.7
                candles.append({
                    "datetime": int(cursor.timestamp() * 1000),
                    "open": round(open_price, 4),
                    "high": round(max(open_price, close) + 1.1, 4),
                    "low": round(min(open_price, close) - 1.0, 4),
                    "close": round(close, 4),
                    "volume": 35_000_000 + (index % 20) * 1_250_000,
                })
                index += 1
            cursor += timedelta(days=1)
        return {
            "symbol": symbol.upper(),
            "empty": False,
            "candles": candles,
            "previousClose": candles[-2]["close"] if len(candles) > 1 else base,
        }
