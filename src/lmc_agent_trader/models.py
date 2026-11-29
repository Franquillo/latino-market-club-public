from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .enums import InstrumentType, OrderType, SignalAction


@dataclass(frozen=True)
class QuoteSnapshot:
    symbol: str
    price: float
    bid: float | None
    ask: float | None
    timestamp: datetime
    previous_close: float | None = None
    net_change_percent: float | None = None
    open_price: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def spread(self) -> float | None:
        if self.bid is None or self.ask is None:
            return None
        return max(0.0, self.ask - self.bid)


@dataclass(frozen=True)
class IndicatorSnapshot:
    symbol: str
    interval_minutes: int
    timestamp: datetime
    close: float
    vwap: float
    ema9: float
    ema20: float
    atr14: float
    relative_volume: float | None
    candle_count: int
    adx14: float | None = None
    atr_expansion: float | None = None
    last_high: float | None = None
    last_low: float | None = None
    rsi14: float | None = None
    ema9_slope: float | None = None
    ema20_slope: float | None = None
    close_change_percent: float | None = None
    ema50: float | None = None
    ema200: float | None = None
    sma20: float | None = None
    bollinger_upper: float | None = None
    bollinger_lower: float | None = None
    bollinger_bandwidth_percent: float | None = None
    bollinger_bandwidth_percentile: float | None = None
    keltner_upper: float | None = None
    keltner_lower: float | None = None
    squeeze_on: bool = False
    squeeze_fired: bool = False
    squeeze_momentum: float | None = None
    roc10: float | None = None

    @property
    def bullish(self) -> bool:
        return self.close > self.vwap and self.ema9 > self.ema20

    @property
    def bearish(self) -> bool:
        return self.close < self.vwap and self.ema9 < self.ema20




@dataclass(frozen=True)
class MarketStructureSnapshot:
    symbol: str
    interval_minutes: int
    as_of: datetime
    latest_completed_candle_at: datetime | None
    latest_completed_close: float | None
    latest_higher_low: float | None = None
    latest_higher_low_at: datetime | None = None
    latest_lower_high: float | None = None
    latest_lower_high_at: datetime | None = None
    confirmed_swing_lows: int = 0
    confirmed_swing_highs: int = 0

@dataclass(frozen=True)
class GexLevel:
    strike: float
    call_gex: float
    put_gex: float
    net_gex: float
    call_open_interest: int = 0
    put_open_interest: int = 0


@dataclass(frozen=True)
class GexHeatmapCell:
    expiration_date: str
    days_to_expiration: int
    strike: float
    call_gex: float
    put_gex: float
    net_gex: float


@dataclass(frozen=True)
class GexSnapshot:
    as_of: datetime
    underlying_price: float
    net_gex: float
    call_gex: float
    put_gex: float
    regime: str
    call_wall: float | None
    put_wall: float | None
    dominant_gamma_strike: float | None
    local_flip_strike: float | None
    contracts_used: int
    levels: tuple[GexLevel, ...] = ()
    modeled_zero_gamma: float | None = None
    gamma_slope: float | None = None
    call_wall_strength: float = 0.0
    put_wall_strength: float = 0.0
    magnet_strike: float | None = None
    dealer_pressure_score: float = 50.0
    dealer_pressure_label: str = "MIXED"
    confidence_score: float = 0.0
    confidence_label: str = "LOW"
    gamma_coverage_percent: float = 0.0
    iv_coverage_percent: float = 0.0
    expirations_used: int = 0
    strike_span_low: float | None = None
    strike_span_high: float | None = None
    heatmap: tuple[GexHeatmapCell, ...] = ()
    maximum_dte: int = 0
    methodology: str = "Open-interest gamma proxy; calls positive and puts negative. Zero gamma is modeled from reported gamma and IV. Dealer positioning is estimated, not observed."


@dataclass(frozen=True)
class DecisionCheck:
    name: str
    passed: bool
    required: bool = True
    category: str = "Technical"
    detail: str = ""
    weight: float = 0.0
    points: float = 0.0
    status: str = ""


@dataclass(frozen=True)
class DataQualityCheck:
    name: str
    passed: bool
    detail: str
    critical: bool = True


@dataclass(frozen=True)
class OptionCandidate:
    symbol: str
    put_call: str
    description: str
    expiration_date: str
    days_to_expiration: int
    strike: float
    delta: float | None
    bid: float | None
    ask: float | None
    mark: float | None
    volume: int
    open_interest: int
    spread: float | None
    score: float
    reasons: tuple[str, ...] = ()
    spread_percent: float | None = None
    estimated_debit: float | None = None
    quote_timestamp: datetime | None = None
    score_components: tuple[tuple[str, float], ...] = ()
    selection_profile: str = ""

    @property
    def friendly_name(self) -> str:
        side = "Call" if self.put_call.upper() == "CALL" else "Put"
        dte = f"{self.days_to_expiration}DTE"
        return f"QQQ ${self.strike:,.0f} {side} · {self.expiration_date} · {dte}"


@dataclass(frozen=True)
class PriceLevel:
    name: str
    value: float
    category: str
    timeframe: str
    distance_atr: float | None = None
    role: str = "REFERENCE"


@dataclass(frozen=True)
class MarketLevelSnapshot:
    previous_day_high: float | None = None
    previous_day_low: float | None = None
    previous_close: float | None = None
    previous_week_high: float | None = None
    previous_week_low: float | None = None
    previous_month_high: float | None = None
    previous_month_low: float | None = None
    premarket_high: float | None = None
    premarket_low: float | None = None
    opening_range_15_high: float | None = None
    opening_range_15_low: float | None = None
    opening_range_30_high: float | None = None
    opening_range_30_low: float | None = None
    session_volume_poc: float | None = None
    session_value_area_high: float | None = None
    session_value_area_low: float | None = None
    nearest_support: PriceLevel | None = None
    nearest_resistance: PriceLevel | None = None
    reaction_levels: tuple[PriceLevel, ...] = ()


@dataclass(frozen=True)
class TimeframeContextSnapshot:
    timeframe: str
    close: float
    trend: str
    structure: str
    score: float
    ema_alignment: str
    rsi14: float | None = None
    adx14: float | None = None
    bollinger_bandwidth_percentile: float | None = None
    sma20: float | None = None
    bollinger_upper: float | None = None
    bollinger_lower: float | None = None
    atr14: float | None = None
    relative_volume: float | None = None
    last_high: float | None = None
    last_low: float | None = None
    squeeze_state: str = "OFF"
    momentum: float | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class MarketContextV2:
    as_of: datetime
    overall_direction: str
    overall_score: float
    higher_timeframe_score: float
    session_score: float
    execution_score: float
    alignment_label: str
    timeframes: tuple[TimeframeContextSnapshot, ...] = ()
    levels: MarketLevelSnapshot | None = None
    compression_timeframes: tuple[str, ...] = ()
    expansion_timeframes: tuple[str, ...] = ()
    squeeze_fired_timeframes: tuple[str, ...] = ()
    trade_style: str = "NEUTRAL"
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class LiveMarketSnapshot:
    collected_at: datetime
    market_session: str
    qqq_quote: QuoteSnapshot
    vix_quote: QuoteSnapshot | None
    qqq_1m: IndicatorSnapshot
    qqq_5m: IndicatorSnapshot
    spy_5m: IndicatorSnapshot
    option_chain_underlying_price: float | None
    option_contract_count: int
    checks: tuple[DataQualityCheck, ...]
    call_candidate: OptionCandidate | None = None
    put_candidate: OptionCandidate | None = None
    dia_5m: IndicatorSnapshot | None = None
    iwm_5m: IndicatorSnapshot | None = None
    session_open: datetime | None = None
    session_close: datetime | None = None
    early_close: bool = False
    qqq_5m_structure: MarketStructureSnapshot | None = None
    gex: GexSnapshot | None = None
    gex_full: GexSnapshot | None = None
    qqq_2m: IndicatorSnapshot | None = None
    qqq_15m: IndicatorSnapshot | None = None
    qqq_1m_structure: MarketStructureSnapshot | None = None
    qqq_2m_structure: MarketStructureSnapshot | None = None
    context_v2: MarketContextV2 | None = None

    @property
    def ready_for_analysis(self) -> bool:
        return all(check.passed for check in self.checks if check.critical)

    @property
    def market_health_snapshots(self) -> tuple[IndicatorSnapshot, ...]:
        values: list[IndicatorSnapshot] = [self.qqq_5m, self.spy_5m]
        if self.dia_5m is not None:
            values.append(self.dia_5m)
        if self.iwm_5m is not None:
            values.append(self.iwm_5m)
        return tuple(values)

    @property
    def bullish_market_count(self) -> int:
        return sum(item.bullish for item in self.market_health_snapshots)

    @property
    def bearish_market_count(self) -> int:
        return sum(item.bearish for item in self.market_health_snapshots)


@dataclass(frozen=True)
class MarketContext:
    timestamp: datetime
    qqq_price: float
    qqq_vwap: float
    qqq_ema9: float
    qqq_ema20: float
    spx_above_vwap: bool
    breadth_percent: float
    vix_change_percent: float


@dataclass(frozen=True)
class StrategySignal:
    action: SignalAction
    confidence: float
    reason: str
    context: MarketContext


@dataclass(frozen=True)
class AgentDecision:
    timestamp: datetime
    action: str
    confidence: float
    bias: str
    reasons: tuple[str, ...]
    blockers: tuple[str, ...]
    selected_contract: str | None = None
    call_alignment: float = 0.0
    put_alignment: float = 0.0
    call_checks: tuple[DecisionCheck, ...] = ()
    put_checks: tuple[DecisionCheck, ...] = ()
    grade: str = "HOLD"
    hard_rules_passed: bool = False
    hard_failures: tuple[str, ...] = ()
    regime_name: str = "UNCLASSIFIED"
    regime_confidence: float = 0.0
    setup_assessments: tuple[EntrySetupAssessment, ...] = ()
    selected_setup: str | None = None
    context_score: float = 0.0
    session_score: float = 0.0
    trend_score: float = 0.0
    setup_score: float = 0.0
    trigger_score: float = 0.0
    execution_score: float = 0.0
    location_score: float = 0.0
    gex_context_score: float = 0.0
    trade_style: str = "NEUTRAL"
    primary_trend: str = "RANGE"
    market_phase: str = "RANGE"
    trend_confidence: float = 0.0
    trend_structure_intact: bool = False
    trend_invalidation_level: float | None = None
    trend_entry_side: str = "NONE"
    trend_entry_ready: bool = False
    trend_waiting_for: str = ""
    trend_reasons: tuple[str, ...] = ()
    market_brain_state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MarketRegimeAssessment:
    name: str
    direction: str
    confidence: float
    reasons: tuple[str, ...] = ()
    allowed_setups: tuple[str, ...] = ()
    avoided_setups: tuple[str, ...] = ()


@dataclass(frozen=True)
class EntrySetupAssessment:
    name: str
    display_name: str
    side: str
    state: str
    score: float
    reason: str
    waiting_for: str = ""
    trigger_detail: str = ""

    @property
    def triggered(self) -> bool:
        return self.state == "TRIGGERED"


@dataclass(frozen=True)
class DefenseAssessment:
    score: float
    level: str
    action: str
    signals: tuple[str, ...] = ()
    minimum_lock_r: float | None = None
    exit_now: bool = False

@dataclass(frozen=True)
class TradeIntent:
    symbol: str
    instrument: InstrumentType
    quantity: int
    order_type: OrderType
    entry_price: float
    stop_price: float
    target_price: float
    quote_timestamp: datetime
    option_bid: float | None = None
    option_ask: float | None = None

    @property
    def reward_to_risk(self) -> float:
        risk = abs(self.entry_price - self.stop_price)
        reward = abs(self.target_price - self.entry_price)
        return 0.0 if risk == 0 else reward / risk


@dataclass(frozen=True)
class RiskState:
    open_positions: int = 0
    trades_today: int = 0
    consecutive_losses: int = 0
    daily_pnl: float = 0.0
    weekly_pnl: float = 0.0
    daily_peak_pnl: float = 0.0
    losses_since_daily_peak: int = 0
    best_trade_r_today: float = 0.0
    kill_switch_active: bool = False


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PaperTrade:
    id: int
    status: str
    side: str
    option_symbol: str
    option_description: str
    strike: float
    expiration_date: str
    days_to_expiration: int
    quantity: int
    opened_at: datetime
    closed_at: datetime | None
    trading_date_et: str
    trading_week_et: str
    entry_underlying_price: float
    exit_underlying_price: float | None
    entry_option_price: float
    exit_option_price: float | None
    initial_stop_option_price: float
    current_stop_option_price: float
    target_option_price: float
    highest_option_bid: float
    lowest_option_bid: float
    moved_to_breakeven: bool
    entry_reason: str
    exit_reason: str | None
    realized_pnl: float | None
    max_risk_dollars: float
    entry_fee: float
    exit_fee: float | None
    last_option_bid: float | None
    last_option_ask: float | None
    last_quote_at: datetime | None
    structure_kind: str | None = None
    structure_reference_price: float | None = None
    structure_exit_price: float | None = None
    structure_confirmed_at: datetime | None = None
    setup_name: str = "LEGACY"
    regime_name: str = "UNCLASSIFIED"
    regime_confidence: float = 0.0
    defense_score: float = 0.0
    defense_level: str = "HEALTHY"

    @property
    def current_option_price(self) -> float:
        return self.last_option_bid if self.last_option_bid is not None else self.entry_option_price

    @property
    def unrealized_pnl(self) -> float:
        if self.status != "OPEN":
            return 0.0
        estimated_exit_fee = self.entry_fee
        return round((self.current_option_price - self.entry_option_price) * 100.0 * self.quantity - self.entry_fee - estimated_exit_fee, 2)

    @property
    def risk_per_contract(self) -> float:
        return round((self.entry_option_price - self.initial_stop_option_price) * 100.0, 2)


@dataclass(frozen=True)
class PaperEngineResult:
    timestamp: datetime
    action: str
    message: str
    position: PaperTrade | None = None
    closed_trade: PaperTrade | None = None
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShadowTrade:
    id: int
    status: str
    signal_key: str
    side: str
    setup_name: str
    regime_name: str
    regime_confidence: float
    option_symbol: str
    option_description: str
    strike: float
    expiration_date: str
    days_to_expiration: int
    quantity: int
    opened_at: datetime
    closed_at: datetime | None
    trading_date_et: str
    entry_underlying_price: float
    exit_underlying_price: float | None
    entry_option_price: float
    exit_option_price: float | None
    initial_stop_option_price: float
    current_stop_option_price: float
    highest_option_bid: float
    lowest_option_bid: float
    entry_fee: float
    exit_fee: float | None
    realized_pnl: float | None
    entry_reason: str
    exit_reason: str | None
    last_option_bid: float | None
    last_option_ask: float | None
    last_quote_at: datetime | None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def current_option_price(self) -> float:
        return self.last_option_bid if self.last_option_bid is not None else self.entry_option_price

    @property
    def unrealized_pnl(self) -> float:
        if self.status != "OPEN":
            return 0.0
        estimated_exit_fee = self.entry_fee
        return round((self.current_option_price - self.entry_option_price) * 100.0 * self.quantity - self.entry_fee - estimated_exit_fee, 2)


@dataclass(frozen=True)
class ShadowEngineResult:
    timestamp: datetime
    opened_ids: tuple[int, ...] = ()
    closed_ids: tuple[int, ...] = ()
    managing_count: int = 0
    rejected_count: int = 0
    reentry_attempts: int = 0
    messages: tuple[str, ...] = ()

    @property
    def action(self) -> str:
        if self.opened_ids:
            return "SHADOW_ENTERED"
        if self.closed_ids:
            return "SHADOW_EXITED"
        if self.managing_count:
            return "SHADOW_MANAGING"
        return "SHADOW_IDLE"


@dataclass(frozen=True)
class PaperPerformance:
    closed_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float = 0.0
    total_pnl: float = 0.0
    average_winner: float = 0.0
    average_loser: float = 0.0
    profit_factor: float | None = None
    expectancy: float = 0.0
    max_drawdown: float = 0.0
    calls_pnl: float = 0.0
    puts_pnl: float = 0.0
