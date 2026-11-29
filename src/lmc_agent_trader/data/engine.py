from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from ..market_clock import market_session_details
from ..models import DataQualityCheck, IndicatorSnapshot, LiveMarketSnapshot, QuoteSnapshot
from .gex import calculate_gex_snapshot
from .context_engine import build_market_context_v2, resample_calendar_candles, resample_regular_session
from .indicators import calculate_indicators, calculate_market_structure, candles_to_frame, resample_candles
from .options import select_option_candidate


class MarketDataEngine:
    """Collect and validate one read-only market snapshot."""

    def __init__(
        self,
        broker: Any,
        risk_config: dict[str, Any],
        data_config: dict[str, Any],
        option_config: dict[str, Any],
        gex_config: dict[str, Any] | None = None,
    ):
        self.broker = broker
        self.risk_config = risk_config
        self.data_config = data_config
        self.option_config = option_config
        self.gex_config = gex_config or {}
        self.last_option_chain: dict[str, Any] = {}
        self._context_cache: dict[str, Any] | None = None
        self._context_cache_at: datetime | None = None
        self.last_frames: dict[str, Any] = {}

    def collect(self, now: datetime | None = None) -> LiveMarketSnapshot:
        # The live collection timestamp must represent the END of the API cycle.
        # Schwab can timestamp an option quote a few seconds after the cycle
        # begins. Using the beginning of the cycle made a valid quote appear to
        # be "in the future" when the final risk governor evaluated it.
        fixed_now = now
        collected_at = now or datetime.now(timezone.utc)
        if collected_at.tzinfo is None:
            collected_at = collected_at.replace(tzinfo=timezone.utc)
        else:
            collected_at = collected_at.astimezone(timezone.utc)
        session_info = market_session_details(collected_at)

        primary = str(self.data_config.get("primary_symbol", "QQQ")).upper()
        qqq_quote = self.broker.get_quote(primary)
        vix_quote = self._get_first_quote(self.data_config.get("vix_quote_symbols", ["$VIX", "VIX"]))

        qqq_1m, qqq_1m_frame = self._indicator_and_frame(
            primary, 1, int(self.data_config.get("one_minute_lookback_days", 5))
        )
        qqq_2m_frame = resample_candles(qqq_1m_frame, 2)
        qqq_15m_frame = resample_candles(qqq_1m_frame, 15)
        qqq_2m = calculate_indicators(primary, 2, qqq_2m_frame)
        qqq_15m = calculate_indicators(primary, 15, qqq_15m_frame)

        context_inputs = self._collect_context_inputs(primary, collected_at)
        qqq_extended_1m_frame = context_inputs["extended_1m_frame"]
        qqq_30m = context_inputs["qqq_30m"]
        qqq_30m_frame = context_inputs["qqq_30m_frame"]
        qqq_1h = context_inputs["qqq_1h"]
        qqq_1h_frame = context_inputs["qqq_1h_frame"]
        qqq_4h = context_inputs["qqq_4h"]
        qqq_4h_frame = context_inputs["qqq_4h_frame"]
        qqq_daily = context_inputs["qqq_daily"]
        qqq_daily_frame = context_inputs["qqq_daily_frame"]
        qqq_weekly = context_inputs["qqq_weekly"]
        qqq_weekly_frame = context_inputs["qqq_weekly_frame"]
        qqq_monthly = context_inputs["qqq_monthly"]
        qqq_monthly_frame = context_inputs["qqq_monthly_frame"]

        health_symbols = [str(item).upper() for item in self.data_config.get(
            "market_health_symbols", ["QQQ", "SPY", "DIA", "IWM"]
        )]
        if primary not in health_symbols:
            health_symbols.insert(0, primary)
        health: dict[str, IndicatorSnapshot] = {}
        qqq_5m_frame = None
        for symbol in health_symbols:
            indicator, frame = self._indicator_and_frame(
                symbol,
                5,
                int(self.data_config.get("five_minute_lookback_days", 10)),
            )
            health[symbol] = indicator
            if symbol == primary:
                qqq_5m_frame = frame
        qqq_5m = health[primary]
        pivot_left = int(self.data_config.get("structure_pivot_left_bars", 2))
        pivot_right = int(self.data_config.get("structure_pivot_right_bars", 2))
        qqq_1m_structure = calculate_market_structure(
            primary, 1, qqq_1m_frame, as_of=collected_at,
            pivot_left_bars=pivot_left, pivot_right_bars=pivot_right,
        )
        qqq_2m_structure = calculate_market_structure(
            primary, 2, qqq_2m_frame, as_of=collected_at,
            pivot_left_bars=pivot_left, pivot_right_bars=pivot_right,
        )
        qqq_5m_structure = calculate_market_structure(
            primary, 5, qqq_5m_frame, as_of=collected_at,
            pivot_left_bars=pivot_left, pivot_right_bars=pivot_right,
        )
        spy_5m = health.get("SPY") or qqq_5m
        dia_5m = health.get("DIA")
        iwm_5m = health.get("IWM")

        context_v2 = build_market_context_v2(
            symbol=primary,
            as_of=collected_at,
            price=qqq_quote.price,
            atr_reference=qqq_5m.atr14,
            frames={
                "1M": qqq_1m_frame, "2M": qqq_2m_frame, "5M": qqq_5m_frame,
                "15M": qqq_15m_frame, "30M": qqq_30m_frame, "1H": qqq_1h_frame,
                "4H": qqq_4h_frame, "DAILY": qqq_daily_frame,
                "WEEKLY": qqq_weekly_frame, "MONTHLY": qqq_monthly_frame,
            },
            indicators={
                "1M": qqq_1m, "2M": qqq_2m, "5M": qqq_5m,
                "15M": qqq_15m, "30M": qqq_30m, "1H": qqq_1h,
                "4H": qqq_4h, "DAILY": qqq_daily,
                "WEEKLY": qqq_weekly, "MONTHLY": qqq_monthly,
            },
            regular_1m_frame=qqq_1m_frame,
            extended_1m_frame=qqq_extended_1m_frame,
            daily_frame=qqq_daily_frame,
        )

        chain = self.broker.get_option_chain(
            primary,
            strike_count=int(self.option_config.get("strike_count", 40)),
        )
        self.last_option_chain = chain

        # Refresh the timestamp after all network calls. Deterministic tests that
        # inject ``now`` keep their supplied timestamp.
        if fixed_now is None:
            collected_at = datetime.now(timezone.utc)
            session_info = market_session_details(collected_at)

        chain_underlying = _number(chain.get("underlyingPrice"))
        contract_count = int(_number(chain.get("numberOfContracts")) or 0)
        call_candidate = select_option_candidate(
            chain, "CALL", self.option_config, now=collected_at, underlying_price=qqq_quote.price
        )
        put_candidate = select_option_candidate(
            chain, "PUT", self.option_config, now=collected_at, underlying_price=qqq_quote.price
        )
        trade_gex_config = dict(self.gex_config)
        trade_gex_config["maximum_dte"] = int(
            self.gex_config.get("decision_maximum_dte", self.gex_config.get("maximum_dte", 7))
        )
        full_gex_config = dict(self.gex_config)
        full_gex_config["maximum_dte"] = int(
            self.gex_config.get("dashboard_maximum_dte", max(30, trade_gex_config["maximum_dte"]))
        )
        gex = calculate_gex_snapshot(
            chain,
            underlying_price=qqq_quote.price,
            config=trade_gex_config,
            as_of=collected_at,
        )
        gex_full = calculate_gex_snapshot(
            chain,
            underlying_price=qqq_quote.price,
            config=full_gex_config,
            as_of=collected_at,
        )

        # Expose the normalized frames and indicators to the separate real-time
        # engine. The Streamer overlays the developing 1m candle and rebuilds
        # 2m/5m/15m indicators without repeating REST price-history calls.
        self.last_frames = {
            "1M": qqq_1m_frame.copy(), "2M": qqq_2m_frame.copy(),
            "5M": qqq_5m_frame.copy(), "15M": qqq_15m_frame.copy(),
            "30M": qqq_30m_frame.copy(), "1H": qqq_1h_frame.copy(),
            "4H": qqq_4h_frame.copy(), "DAILY": qqq_daily_frame.copy(),
            "WEEKLY": qqq_weekly_frame.copy(), "MONTHLY": qqq_monthly_frame.copy(),
            "EXTENDED_1M": qqq_extended_1m_frame.copy(),
            "INDICATORS": {
                "1M": qqq_1m, "2M": qqq_2m, "5M": qqq_5m, "15M": qqq_15m,
                "30M": qqq_30m, "1H": qqq_1h, "4H": qqq_4h,
                "DAILY": qqq_daily, "WEEKLY": qqq_weekly, "MONTHLY": qqq_monthly,
            },
        }

        checks = self._validate(
            collected_at=collected_at,
            session=session_info.label,
            quote=qqq_quote,
            qqq_1m=qqq_1m,
            health=tuple(health.values()),
            vix_quote=vix_quote,
            chain_underlying=chain_underlying,
            contract_count=contract_count,
            call_candidate=call_candidate,
            put_candidate=put_candidate,
            exchange_calendar_available=session_info.session_open is not None or not session_info.is_trading_day,
            early_close=session_info.early_close,
        )

        return LiveMarketSnapshot(
            collected_at=collected_at,
            market_session=session_info.label,
            qqq_quote=qqq_quote,
            vix_quote=vix_quote,
            qqq_1m=qqq_1m,
            qqq_5m=qqq_5m,
            spy_5m=spy_5m,
            dia_5m=dia_5m,
            iwm_5m=iwm_5m,
            option_chain_underlying_price=chain_underlying,
            option_contract_count=contract_count,
            checks=tuple(checks),
            call_candidate=call_candidate,
            put_candidate=put_candidate,
            session_open=session_info.session_open,
            session_close=session_info.session_close,
            early_close=session_info.early_close,
            qqq_5m_structure=qqq_5m_structure,
            gex=gex,
            gex_full=gex_full,
            qqq_2m=qqq_2m,
            qqq_15m=qqq_15m,
            qqq_1m_structure=qqq_1m_structure,
            qqq_2m_structure=qqq_2m_structure,
            context_v2=context_v2,
        )

    def _collect_context_inputs(self, primary: str, collected_at: datetime) -> dict[str, Any]:
        refresh_seconds = int(self.data_config.get("higher_timeframe_refresh_seconds", 300))
        cache_age = None
        if self._context_cache_at is not None:
            cache_age = (collected_at - self._context_cache_at).total_seconds()
        if self._context_cache is not None and cache_age is not None and 0 <= cache_age < refresh_seconds:
            return self._context_cache

        extended_frame = None
        if bool(self.data_config.get("premarket_levels_enabled", True)):
            try:
                extended_payload = self.broker.get_price_history(
                    primary,
                    frequency_minutes=1,
                    lookback_days=int(self.data_config.get("extended_hours_lookback_days", 3)),
                    extended_hours=True,
                )
                extended_frame = candles_to_frame(extended_payload)
            except Exception:
                extended_frame = None

        qqq_30m, qqq_30m_frame = self._indicator_and_frame(
            primary, 30, int(self.data_config.get("thirty_minute_lookback_days", 60))
        )
        qqq_1h_frame = resample_regular_session(qqq_30m_frame, 60)
        qqq_4h_frame = resample_regular_session(qqq_30m_frame, 240)
        qqq_1h = calculate_indicators(primary, 60, qqq_1h_frame)
        qqq_4h = calculate_indicators(primary, 240, qqq_4h_frame)
        daily_payload = self.broker.get_daily_price_history(
            primary, lookback_days=int(self.data_config.get("daily_lookback_days", 1100))
        )
        qqq_daily_frame = candles_to_frame(daily_payload)
        qqq_weekly_frame = resample_calendar_candles(qqq_daily_frame, "W-FRI")
        qqq_monthly_frame = resample_calendar_candles(qqq_daily_frame, "ME")
        qqq_daily = calculate_indicators(primary, 1440, qqq_daily_frame)
        qqq_weekly = calculate_indicators(primary, 10080, qqq_weekly_frame)
        qqq_monthly = calculate_indicators(primary, 43200, qqq_monthly_frame)
        self._context_cache = {
            "extended_1m_frame": extended_frame,
            "qqq_30m": qqq_30m, "qqq_30m_frame": qqq_30m_frame,
            "qqq_1h": qqq_1h, "qqq_1h_frame": qqq_1h_frame,
            "qqq_4h": qqq_4h, "qqq_4h_frame": qqq_4h_frame,
            "qqq_daily": qqq_daily, "qqq_daily_frame": qqq_daily_frame,
            "qqq_weekly": qqq_weekly, "qqq_weekly_frame": qqq_weekly_frame,
            "qqq_monthly": qqq_monthly, "qqq_monthly_frame": qqq_monthly_frame,
        }
        self._context_cache_at = collected_at
        return self._context_cache

    def _indicator(self, symbol: str, frequency_minutes: int, lookback_days: int) -> IndicatorSnapshot:
        indicator, _ = self._indicator_and_frame(symbol, frequency_minutes, lookback_days)
        return indicator

    def _indicator_and_frame(self, symbol: str, frequency_minutes: int, lookback_days: int):
        payload = self.broker.get_price_history(
            symbol,
            frequency_minutes=frequency_minutes,
            lookback_days=lookback_days,
            extended_hours=bool(self.data_config.get("include_extended_hours", False)),
        )
        frame = candles_to_frame(payload)
        return calculate_indicators(symbol, frequency_minutes, frame), frame

    def _get_first_quote(self, symbols: list[str]) -> QuoteSnapshot | None:
        for symbol in symbols:
            try:
                return self.broker.get_quote(symbol)
            except Exception:
                continue
        return None

    def _validate(
        self,
        *,
        collected_at: datetime,
        session: str,
        quote: QuoteSnapshot,
        qqq_1m: IndicatorSnapshot,
        health: tuple[IndicatorSnapshot, ...],
        vix_quote: QuoteSnapshot | None,
        chain_underlying: float | None,
        contract_count: int,
        call_candidate: Any,
        put_candidate: Any,
        exchange_calendar_available: bool,
        early_close: bool,
    ) -> list[DataQualityCheck]:
        regular = session == "REGULAR"
        max_quote_age = int(self.risk_config.get("max_quote_age_seconds", 15))
        max_1m_age = int(self.data_config.get("max_one_minute_candle_age_seconds", 180))
        max_5m_age = int(self.data_config.get("max_five_minute_candle_age_seconds", 600))
        max_deviation = float(self.data_config.get("max_price_deviation_percent", 0.50))
        min_candles = int(self.data_config.get("minimum_candles", 20))

        quote_age = max(0.0, (collected_at - quote.timestamp).total_seconds())
        one_minute_age = max(0.0, (collected_at - qqq_1m.timestamp).total_seconds())
        five_minute_ages = [max(0.0, (collected_at - item.timestamp).total_seconds()) for item in health]
        max_health_age = max(five_minute_ages) if five_minute_ages else float("inf")

        depth_detail = ", ".join(f"{item.symbol} 5m={item.candle_count}" for item in health)
        min_depth = min([qqq_1m.candle_count, *[item.candle_count for item in health]])

        checks = [
            DataQualityCheck(
                name="QQQ quote freshness",
                passed=(quote_age <= max_quote_age) if regular else True,
                detail=(
                    f"{quote_age:.0f}s old; limit {max_quote_age}s"
                    if regular
                    else f"{quote_age:.0f}s old; enforced in REGULAR session"
                ),
            ),
            DataQualityCheck(
                name="QQQ 1-minute candle freshness",
                passed=(one_minute_age <= max_1m_age) if regular else True,
                detail=(
                    f"{one_minute_age:.0f}s old; limit {max_1m_age}s"
                    if regular
                    else f"{one_minute_age:.0f}s old; enforced in REGULAR session"
                ),
            ),
            DataQualityCheck(
                name="Market-health 5-minute freshness",
                passed=(max_health_age <= max_5m_age) if regular else True,
                detail=(
                    f"oldest feed {max_health_age:.0f}s; limit {max_5m_age}s"
                    if regular
                    else f"oldest feed {max_health_age:.0f}s; enforced in REGULAR session"
                ),
            ),
            DataQualityCheck(
                name="Minimum candle depth",
                passed=min_depth >= min_candles,
                detail=f"QQQ 1m={qqq_1m.candle_count}; {depth_detail}; minimum {min_candles}",
            ),
            _deviation_check(
                "QQQ quote vs latest 1-minute close",
                quote.price,
                qqq_1m.close,
                max_deviation,
            ),
            _deviation_check(
                "QQQ quote vs option-chain underlying",
                quote.price,
                chain_underlying,
                max_deviation,
            ),
            DataQualityCheck(
                name="Option chain available",
                passed=contract_count > 0,
                detail=f"{contract_count} contracts returned",
            ),
            DataQualityCheck(
                name="VIX quote available",
                passed=vix_quote is not None,
                detail="VIX quote returned" if vix_quote is not None else "No configured VIX symbol returned a quote",
            ),
            DataQualityCheck(
                name="Exchange calendar",
                passed=exchange_calendar_available,
                detail=f"XNYS calendar active; session={session}" + ("; EARLY CLOSE" if early_close else ""),
                critical=True,
            ),
            DataQualityCheck(
                name="Intraday option profile",
                passed=True,
                detail=(
                    f"{self.option_config.get('profile_name', 'Configured')} · allowed DTE "
                    f"{self.option_config.get('allowed_dtes', 'range')} · "
                    f"call={'ready' if call_candidate else 'none'} · put={'ready' if put_candidate else 'none'}"
                ),
                critical=False,
            ),
        ]
        return checks


def _number(value: Any) -> float | None:
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed is not None and math.isfinite(parsed) else None


def _deviation_check(
    name: str,
    reference: float,
    comparison: float | None,
    max_percent: float,
) -> DataQualityCheck:
    if comparison is None or reference == 0:
        return DataQualityCheck(name=name, passed=False, detail="Comparison price unavailable")
    deviation = abs(reference - comparison) / abs(reference) * 100.0
    return DataQualityCheck(
        name=name,
        passed=deviation <= max_percent,
        detail=(
            f"{deviation:.3f}% deviation; limit {max_percent:.3f}% "
            f"(${reference:.2f} vs ${comparison:.2f})"
        ),
    )
