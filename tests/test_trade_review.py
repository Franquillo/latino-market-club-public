from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lmc_agent_trader.models import PaperTrade
from lmc_agent_trader.review import build_trade_review_stats
from lmc_agent_trader.storage import Database

ET = ZoneInfo('America/New_York')


def sample_trade() -> PaperTrade:
    # MockBroker intentionally generates only its most recent weekday sessions.
    # Keep this fixture on the previous completed weekday so review-loader tests
    # do not become empty merely because the calendar has moved past a fixed date.
    session_day = datetime.now(ET).date() - timedelta(days=1)
    while session_day.weekday() >= 5:
        session_day -= timedelta(days=1)
    opened = datetime(
        session_day.year,
        session_day.month,
        session_day.day,
        10,
        0,
        tzinfo=ET,
    ).astimezone(timezone.utc)
    closed = opened + timedelta(minutes=18)
    week_start = session_day - timedelta(days=session_day.weekday())
    return PaperTrade(
        id=1,
        status='CLOSED',
        side='CALL',
        option_symbol='C711',
        option_description='QQQ 711 Call',
        strike=711.0,
        expiration_date=session_day.isoformat(),
        days_to_expiration=0,
        quantity=1,
        opened_at=opened,
        closed_at=closed,
        trading_date_et=session_day.isoformat(),
        trading_week_et=week_start.isoformat(),
        entry_underlying_price=711.0,
        exit_underlying_price=712.2,
        entry_option_price=2.05,
        exit_option_price=2.65,
        initial_stop_option_price=1.54,
        current_stop_option_price=1.54,
        target_option_price=0.0,
        highest_option_bid=2.70,
        lowest_option_bid=1.95,
        moved_to_breakeven=False,
        entry_reason='test',
        exit_reason='5M STRUCTURE BREAK',
        realized_pnl=58.7,
        max_risk_dollars=52.3,
        entry_fee=0.65,
        exit_fee=0.65,
        last_option_bid=2.65,
        last_option_ask=2.70,
        last_quote_at=closed,
        structure_kind='HIGHER_LOW',
        structure_reference_price=711.1,
        structure_exit_price=711.05,
        structure_confirmed_at=opened,
    )


def test_trade_review_stats_compute_mfe_and_mae():
    trade = sample_trade()
    marks = [
        {'marked_at': trade.opened_at.isoformat(), 'qqq_price': 711.0, 'option_bid': 2.00},
        {'marked_at': (trade.opened_at + timedelta(minutes=5)).isoformat(), 'qqq_price': 711.7, 'option_bid': 2.70},
        {'marked_at': (trade.opened_at + timedelta(minutes=10)).isoformat(), 'qqq_price': 710.8, 'option_bid': 1.95},
        {'marked_at': trade.closed_at.isoformat(), 'qqq_price': 712.2, 'option_bid': 2.65},
    ]
    stats = build_trade_review_stats(trade, marks)
    assert stats['max_favorable_excursion_dollars'] == 65.0
    assert stats['max_adverse_excursion_dollars'] == -10.0
    assert stats['peak_option_bid'] == 2.70
    assert stats['worst_option_bid'] == 1.95
    assert stats['held_minutes'] == 18


def test_database_paper_trade_marks_roundtrip(tmp_path: Path):
    db = Database(tmp_path / 'review.db')
    opened = datetime(2026, 8, 4, 14, 0, tzinfo=timezone.utc)
    trade = db.open_paper_trade(
        side='CALL',
        option_symbol='C711',
        option_description='QQQ 711 Call',
        strike=711.0,
        expiration_date='2026-08-04',
        days_to_expiration=0,
        quantity=1,
        opened_at=opened,
        trading_date_et='2026-08-04',
        trading_week_et='2026-08-03',
        entry_underlying_price=711.0,
        entry_option_price=2.05,
        initial_stop_option_price=1.54,
        target_option_price=0.0,
        entry_reason='test',
        max_risk_dollars=52.3,
        entry_fee=0.65,
        option_bid=2.00,
        option_ask=2.05,
        quote_at=opened,
    )
    marked_at = opened + timedelta(minutes=1)
    db.record_trade_mark(
        trade.id,
        marked_at=marked_at,
        phase='MANAGE',
        qqq_price=711.25,
        option_bid=2.35,
        option_ask=2.40,
        qqq_vwap_1m=710.90,
        qqq_ema9_1m=711.10,
        qqq_ema20_1m=710.75,
        structure_reference_price=710.50,
        structure_exit_price=710.45,
    )
    rows = db.paper_trade_marks(trade.id)
    assert len(rows) == 1
    assert rows[0]['phase'] == 'MANAGE'
    assert rows[0]['qqq_price'] == 711.25
    assert rows[0]['option_bid'] == 2.35
    assert rows[0]['structure_exit_price'] == 710.45


def test_interactive_trade_review_charts_have_expected_traces():
    import pandas as pd
    from lmc_agent_trader.review import build_trade_review_charts

    trade = sample_trade()
    start = trade.opened_at - timedelta(minutes=10)
    datetimes = pd.date_range(start=start, periods=30, freq='min', tz='UTC')
    closes = [710.5 + index * 0.05 for index in range(30)]
    frame = pd.DataFrame({
        'datetime': datetimes,
        'datetime_et': datetimes.tz_convert(ET).tz_localize(None),
        'open': [value - 0.02 for value in closes],
        'high': [value + 0.08 for value in closes],
        'low': [value - 0.08 for value in closes],
        'close': closes,
        'volume': [1000 + index * 10 for index in range(30)],
        'vwap': [710.4 + index * 0.04 for index in range(30)],
        'ema9': [710.45 + index * 0.045 for index in range(30)],
        'ema20': [710.42 + index * 0.035 for index in range(30)],
    })
    marks = [
        {'marked_at': trade.opened_at.isoformat(), 'qqq_price': 711.0, 'option_bid': 2.00, 'option_ask': 2.05, 'structure_exit_price': 710.8},
        {'marked_at': (trade.opened_at + timedelta(minutes=5)).isoformat(), 'qqq_price': 711.7, 'option_bid': 2.40, 'option_ask': 2.45, 'structure_exit_price': 711.1},
        {'marked_at': trade.closed_at.isoformat(), 'qqq_price': 712.2, 'option_bid': 2.65, 'option_ask': 2.70, 'structure_exit_price': 711.4},
    ]
    qqq, option = build_trade_review_charts(trade, marks, frame)
    qqq_names = {trace.name for trace in qqq.data}
    option_names = {trace.name for trace in option.data}
    assert {'QQQ', 'VWAP', 'EMA 9', 'EMA 20', 'Volume', 'Entry', 'Exit', '5m structure exit'} <= qqq_names
    assert {'Ask', 'Bid', 'Entry fill', 'Exit fill'} <= option_names
    assert qqq.layout.height == 610
    assert option.layout.height == 380


def test_trade_review_html_is_self_contained():
    import pandas as pd
    from lmc_agent_trader.review import build_trade_review_charts, build_trade_review_html

    trade = sample_trade()
    datetimes = pd.date_range(start=trade.opened_at - timedelta(minutes=2), periods=22, freq='min', tz='UTC')
    frame = pd.DataFrame({
        'datetime': datetimes,
        'datetime_et': datetimes.tz_convert(ET).tz_localize(None),
        'open': [711.0] * 22,
        'high': [711.1] * 22,
        'low': [710.9] * 22,
        'close': [711.02] * 22,
        'volume': [1000] * 22,
        'vwap': [710.95] * 22,
        'ema9': [711.0] * 22,
        'ema20': [710.98] * 22,
    })
    qqq, option = build_trade_review_charts(trade, [], frame)
    report = build_trade_review_html(trade, qqq, option)
    assert b'plotly' in report.lower()
    assert trade.option_symbol.encode() in report


def test_trade_review_uses_requested_indicator_colors_and_long_mas():
    import pandas as pd
    from lmc_agent_trader.review import build_trade_review_charts

    trade = sample_trade()
    datetimes = pd.date_range(start=trade.opened_at - timedelta(minutes=20), periods=50, freq='5min', tz='UTC')
    closes = [710.0 + index * 0.03 for index in range(50)]
    frame = pd.DataFrame({
        'datetime': datetimes,
        'datetime_et': datetimes.tz_convert(ET).tz_localize(None),
        'open': [value - 0.02 for value in closes],
        'high': [value + 0.08 for value in closes],
        'low': [value - 0.08 for value in closes],
        'close': closes,
        'volume': [1000] * 50,
    })
    qqq, _ = build_trade_review_charts(trade, [], frame, timeframe_minutes=5)
    colors = {trace.name: getattr(trace.line, 'color', None) for trace in qqq.data if hasattr(trace, 'line')}
    assert colors['EMA 9'] == '#3fb950'
    assert colors['EMA 20'] == '#f85149'
    assert colors['SMA 50'] == '#f2cc60'
    assert colors['SMA 200'] == '#bc8cff'
    assert colors['VWAP'] == '#ff6ec7'


def test_multi_day_chart_includes_other_trade_buys_and_sells():
    import pandas as pd
    from lmc_agent_trader.review import build_trade_review_charts

    trade = sample_trade()
    datetimes = pd.date_range(start=trade.opened_at - timedelta(hours=1), periods=80, freq='5min', tz='UTC')
    closes = [710.0 + index * 0.02 for index in range(80)]
    frame = pd.DataFrame({
        'datetime': datetimes,
        'datetime_et': datetimes.tz_convert(ET).tz_localize(None),
        'open': [value - 0.02 for value in closes],
        'high': [value + 0.08 for value in closes],
        'low': [value - 0.08 for value in closes],
        'close': closes,
        'volume': [1000] * 80,
    })
    other_open = trade.opened_at + timedelta(minutes=25)
    other_close = other_open + timedelta(minutes=15)
    all_trades = [{
        'id': 2,
        'side': 'PUT',
        'option_symbol': 'P710',
        'quantity': 2,
        'opened_at': other_open.isoformat(),
        'closed_at': other_close.isoformat(),
        'entry_underlying_price': 711.3,
        'exit_underlying_price': 710.6,
        'entry_option_price': 1.75,
        'exit_option_price': 2.10,
        'realized_pnl': 68.7,
        'exit_reason': 'TEST EXIT',
    }]
    qqq, _ = build_trade_review_charts(
        trade,
        [],
        frame,
        timeframe_minutes=5,
        lookback_trading_days=3,
        review_mode='MULTI_DAY',
        all_trades=all_trades,
    )
    names = {trace.name for trace in qqq.data}
    assert 'All PUT buys' in names
    assert 'All sells' in names


def test_review_loader_supports_two_and_sixty_minute_candles():
    from lmc_agent_trader.broker import MockBroker
    from lmc_agent_trader.review import load_trade_underlying_frame

    trade = sample_trade()
    broker = MockBroker()
    two_minute = load_trade_underlying_frame(
        broker,
        trade,
        timeframe_minutes=2,
        lookback_trading_days=3,
    )
    sixty_minute = load_trade_underlying_frame(
        broker,
        trade,
        timeframe_minutes=60,
        lookback_trading_days=7,
    )
    assert not two_minute.empty
    assert not sixty_minute.empty
    assert {'ema9', 'ema20', 'sma50', 'sma200', 'vwap'} <= set(two_minute.columns)
    assert {'ema9', 'ema20', 'sma50', 'sma200', 'vwap'} <= set(sixty_minute.columns)
    two_dates = set(two_minute['datetime_et'].dt.date)
    sixty_dates = set(sixty_minute['datetime_et'].dt.date)
    assert len(two_dates) <= 3
    assert len(sixty_dates) <= 7


def test_review_moving_averages_are_timeframe_specific():
    from lmc_agent_trader.broker import MockBroker
    from lmc_agent_trader.review import load_trade_underlying_frame

    trade = sample_trade()
    broker = MockBroker()
    two_minute = load_trade_underlying_frame(
        broker,
        trade,
        timeframe_minutes=2,
        lookback_trading_days=3,
    )
    five_minute = load_trade_underlying_frame(
        broker,
        trade,
        timeframe_minutes=5,
        lookback_trading_days=3,
    )
    assert not two_minute.empty
    assert not five_minute.empty
    assert float(two_minute['sma50'].iloc[-1]) != float(five_minute['sma50'].iloc[-1])
    assert float(two_minute['sma200'].iloc[-1]) != float(five_minute['sma200'].iloc[-1])
