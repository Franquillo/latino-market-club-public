from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
from math import ceil
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from ..data.indicators import candles_to_frame
from ..formatting import format_money
from ..models import PaperTrade

ET = "America/New_York"
BG = "#0d1117"
PANEL = "#111820"
GRID = "rgba(139,148,158,0.14)"
TEXT = "#e6edf3"
MUTED = "#8b949e"
GREEN = "#3fb950"
RED = "#f85149"
BLUE = "#58a6ff"
PINK = "#ff6ec7"
YELLOW = "#f2cc60"
PURPLE = "#bc8cff"
ORANGE = "#f2a65a"
GOLD = "#d29922"

SUPPORTED_REVIEW_TIMEFRAMES = (2, 5, 15, 30, 60)
SUPPORTED_REVIEW_LOOKBACKS = (1, 3, 7)


def load_trade_underlying_frame(
    broker: Any,
    trade: PaperTrade,
    symbol: str = "QQQ",
    *,
    timeframe_minutes: int = 5,
    lookback_trading_days: int = 1,
) -> pd.DataFrame:
    """Fetch, aggregate and prepare QQQ candles for visual trade review.

    The frame contains only the requested 1/3/7 trading-day display window,
    but moving-average calculations use a longer warm-up history so EMA9/EMA20
    and SMA50/SMA200 do not restart at the left edge of the chart.
    """
    if timeframe_minutes not in SUPPORTED_REVIEW_TIMEFRAMES:
        raise ValueError(f"Supported review timeframes: {SUPPORTED_REVIEW_TIMEFRAMES}")
    if lookback_trading_days not in SUPPORTED_REVIEW_LOOKBACKS:
        raise ValueError(f"Supported review lookbacks: {SUPPORTED_REVIEW_LOOKBACKS}")

    source_interval = 1 if timeframe_minutes == 2 else 30 if timeframe_minutes == 60 else timeframe_minutes
    trading_days_for_sma200 = max(2, ceil((200 * timeframe_minutes) / 390) + 3)
    calendar_days = min(120, max(10, int(trading_days_for_sma200 * 1.8), lookback_trading_days * 3 + 4))
    payload = broker.get_price_history(
        symbol,
        frequency_minutes=source_interval,
        lookback_days=calendar_days,
        extended_hours=False,
    )
    raw = candles_to_frame(payload)
    if raw.empty:
        return raw

    raw = raw.sort_values("datetime").copy()
    raw["datetime_et"] = raw["datetime"].dt.tz_convert(ET).dt.tz_localize(None)
    frame = _resample_candles(raw, timeframe_minutes, source_interval)
    if frame.empty:
        return frame

    frame = _add_review_indicators(frame)
    anchor_date = _et_naive(trade.opened_at).date()
    eligible_dates = sorted({value for value in frame["datetime_et"].dt.date if value <= anchor_date})
    if not eligible_dates:
        return frame.iloc[0:0].copy()
    selected_dates = set(eligible_dates[-lookback_trading_days:])
    display = frame.loc[frame["datetime_et"].dt.date.isin(selected_dates)].copy()
    display.attrs["timeframe_minutes"] = timeframe_minutes
    display.attrs["lookback_trading_days"] = lookback_trading_days
    display.attrs["anchor_date"] = anchor_date.isoformat()
    return display.reset_index(drop=True)


def build_trade_review_stats(trade: PaperTrade, marks: list[dict[str, Any]]) -> dict[str, float | str | None]:
    if not marks:
        return {
            "max_favorable_excursion_dollars": None,
            "max_adverse_excursion_dollars": None,
            "peak_option_bid": None,
            "worst_option_bid": None,
            "held_minutes": _held_minutes(trade),
        }
    bids = [float(mark["option_bid"]) for mark in marks if mark.get("option_bid") is not None]
    qqqs = [float(mark["qqq_price"]) for mark in marks if mark.get("qqq_price") is not None]
    peak_bid = max(bids) if bids else None
    worst_bid = min(bids) if bids else None
    mfe = None if peak_bid is None else round((peak_bid - trade.entry_option_price) * 100.0 * trade.quantity, 2)
    mae = None if worst_bid is None else round((worst_bid - trade.entry_option_price) * 100.0 * trade.quantity, 2)
    return {
        "max_favorable_excursion_dollars": mfe,
        "max_adverse_excursion_dollars": mae,
        "peak_option_bid": peak_bid,
        "worst_option_bid": worst_bid,
        "qqq_high_during_marks": None if not qqqs else max(qqqs),
        "qqq_low_during_marks": None if not qqqs else min(qqqs),
        "held_minutes": _held_minutes(trade),
    }


def build_trade_review_charts(
    trade: PaperTrade,
    marks: list[dict[str, Any]],
    underlying_frame: pd.DataFrame,
    *,
    pre_entry_minutes: int = 20,
    post_exit_minutes: int = 10,
    timeframe_minutes: int = 5,
    lookback_trading_days: int = 1,
    review_mode: str = "TRADE_DETAIL",
    all_trades: list[dict[str, Any]] | None = None,
) -> tuple[go.Figure, go.Figure]:
    """Return interactive QQQ and option-premium review charts."""
    marks_df = _marks_frame(marks)
    qqq_fig = _build_qqq_chart(
        trade,
        marks_df,
        underlying_frame,
        pre_entry_minutes=pre_entry_minutes,
        post_exit_minutes=post_exit_minutes,
        timeframe_minutes=timeframe_minutes,
        lookback_trading_days=lookback_trading_days,
        review_mode=review_mode,
        all_trades=all_trades or [],
    )
    option_fig = _build_option_chart(trade, marks_df)
    return qqq_fig, option_fig


def build_trade_review_html(trade: PaperTrade, qqq_fig: go.Figure, option_fig: go.Figure) -> bytes:
    title = f"Trade #{trade.id} · {trade.side} · {escape(trade.option_symbol)}"
    summary = (
        f"Entry {format_money(trade.entry_option_price)} · "
        f"Exit {'—' if trade.exit_option_price is None else format_money(trade.exit_option_price)} · "
        f"P&L {'OPEN' if trade.realized_pnl is None else format_money(trade.realized_pnl, signed=True)}"
    )
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>body{{margin:0;background:{BG};color:{TEXT};font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}}.wrap{{max-width:1500px;margin:auto;padding:20px}}h1{{font-size:22px;margin:0 0 4px}}p{{color:{MUTED};margin:0 0 16px}}</style></head>
<body><div class="wrap"><h1>{title}</h1><p>{summary}</p>
{qqq_fig.to_html(full_html=False, include_plotlyjs=True, config=_plotly_config())}
{option_fig.to_html(full_html=False, include_plotlyjs=False, config=_plotly_config())}
</div></body></html>"""
    return html.encode("utf-8")


def _build_qqq_chart(
    trade: PaperTrade,
    marks_df: pd.DataFrame,
    underlying_frame: pd.DataFrame,
    *,
    pre_entry_minutes: int,
    post_exit_minutes: int,
    timeframe_minutes: int,
    lookback_trading_days: int,
    review_mode: str,
    all_trades: list[dict[str, Any]],
) -> go.Figure:
    opened = _et_naive(trade.opened_at)
    last_time = _et_naive(trade.closed_at) if trade.closed_at is not None else _latest_review_time(marks_df, opened)

    frame = underlying_frame.copy()
    if not frame.empty:
        if "datetime_et" not in frame.columns:
            frame["datetime_et"] = pd.to_datetime(frame["datetime"], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
        required_lines = {"ema9", "ema20", "sma50", "sma200", "vwap"}
        if not required_lines.issubset(frame.columns):
            frame = _add_review_indicators(frame)

    mode = review_mode.upper().strip()
    if mode == "MULTI_DAY" and not frame.empty:
        range_start = frame["datetime_et"].min().to_pydatetime()
        range_end = (frame["datetime_et"].max() + pd.Timedelta(minutes=timeframe_minutes)).to_pydatetime()
    else:
        range_start = opened - timedelta(minutes=max(5, pre_entry_minutes))
        range_end = last_time + timedelta(minutes=max(2, post_exit_minutes))
        if not frame.empty:
            frame = frame.loc[(frame["datetime_et"] >= range_start) & (frame["datetime_et"] <= range_end)].copy()

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.025,
        row_heights=[0.78, 0.22],
    )

    if not frame.empty:
        candle_colors = [GREEN if close >= open_ else RED for open_, close in zip(frame["open"], frame["close"])]
        fig.add_trace(
            go.Candlestick(
                x=frame["datetime_et"],
                open=frame["open"],
                high=frame["high"],
                low=frame["low"],
                close=frame["close"],
                name="QQQ",
                increasing_line_color=GREEN,
                increasing_fillcolor=GREEN,
                decreasing_line_color=RED,
                decreasing_fillcolor=RED,
                whiskerwidth=0.35,
                hovertext=[
                    (
                        f"O {format_money(o)}<br>H {format_money(h)}<br>"
                        f"L {format_money(l)}<br>C {format_money(c)}<br>Vol {int(v):,}"
                    )
                    for o, h, l, c, v in zip(frame["open"], frame["high"], frame["low"], frame["close"], frame["volume"])
                ],
                hoverinfo="text+x",
            ),
            row=1,
            col=1,
        )
        # Requested visual standard: EMA9 green, EMA20 red, SMA50 yellow,
        # SMA200 purple and VWAP pink.
        fig.add_trace(_line_trace(frame, "ema9", "EMA 9", GREEN, 1.9), row=1, col=1)
        fig.add_trace(_line_trace(frame, "ema20", "EMA 20", RED, 1.9), row=1, col=1)
        fig.add_trace(_line_trace(frame, "sma50", "SMA 50", YELLOW, 1.9), row=1, col=1)
        fig.add_trace(_line_trace(frame, "sma200", "SMA 200", PURPLE, 2.1), row=1, col=1)
        fig.add_trace(_line_trace(frame, "vwap", "VWAP", PINK, 2.2), row=1, col=1)
        fig.add_trace(
            go.Bar(
                x=frame["datetime_et"],
                y=frame["volume"],
                name="Volume",
                marker_color=candle_colors,
                opacity=0.56,
                hovertemplate="%{x|%B %-d %Y · %I:%M %p ET}<br>Volume %{y:,.0f}<extra></extra>",
            ),
            row=2,
            col=1,
        )

    active_end = _et_naive(trade.closed_at) if trade.closed_at is not None else last_time
    fig.add_vrect(
        x0=opened,
        x1=active_end,
        fillcolor=GREEN if trade.side == "CALL" else RED,
        opacity=0.075,
        line_width=0,
        row="all",
        col=1,
    )

    _add_all_trade_markers(fig, all_trades, trade.id, range_start, range_end)
    _add_selected_trade_markers(fig, trade)
    _add_structure_trace(fig, trade, marks_df)

    if not frame.empty:
        current_price = float(frame["close"].iloc[-1])
        fig.add_hline(y=current_price, line=dict(color="rgba(230,237,243,0.36)", width=1, dash="dot"), row=1, col=1)
        fig.add_annotation(
            x=range_end,
            y=current_price,
            xref="x",
            yref="y",
            text=f" {format_money(current_price)}",
            showarrow=False,
            xanchor="right",
            bgcolor="rgba(22,27,34,0.92)",
            bordercolor="rgba(139,148,158,0.35)",
            font=dict(color=TEXT, size=10),
        )

    status = "OPEN" if trade.status == "OPEN" else f"CLOSED · {trade.exit_reason or 'Exit'}"
    pnl_text = "OPEN" if trade.realized_pnl is None else format_money(trade.realized_pnl, signed=True)
    scope_text = "Selected trade" if mode != "MULTI_DAY" else f"{lookback_trading_days} trading day{'s' if lookback_trading_days != 1 else ''} · all trades"
    title = (
        f"<b>QQQ market review</b>  ·  {timeframe_minutes}m candles  ·  {scope_text}  ·  "
        f"Trade #{trade.id} {trade.side}  ·  {status}  ·  P&L {pnl_text}"
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=BG,
        plot_bgcolor=PANEL,
        font=dict(color=TEXT, family="-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif", size=11),
        title=dict(text=title, x=0.01, xanchor="left", y=0.98, font=dict(size=15, color=TEXT)),
        height=650 if mode == "MULTI_DAY" else 610,
        margin=dict(l=60, r=24, t=62, b=35),
        hovermode="x unified",
        dragmode="zoom",
        legend=dict(
            orientation="h",
            x=0.01,
            y=1.055,
            bgcolor="rgba(13,17,23,0.55)",
            borderwidth=0,
            font=dict(size=10),
        ),
        xaxis_rangeslider_visible=False,
    )
    _style_axes(fig, range_start, range_end, multi_day=mode == "MULTI_DAY")
    fig.update_yaxes(title_text="QQQ", row=1, col=1, side="right", tickformat=".2f")
    fig.update_yaxes(title_text="Volume", row=2, col=1, side="right", showgrid=False, tickformat="~s")
    return fig


def _build_option_chart(trade: PaperTrade, marks_df: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    opened = _et_naive(trade.opened_at)

    if marks_df.empty:
        times = [opened]
        bids = [trade.last_option_bid if trade.last_option_bid is not None else trade.entry_option_price]
        asks = [trade.last_option_ask if trade.last_option_ask is not None else trade.entry_option_price]
    else:
        option_marks = marks_df.loc[marks_df["marked_at_et"] >= opened].copy()
        times = option_marks["marked_at_et"].tolist()
        bids = option_marks["option_bid"].tolist()
        asks = option_marks["option_ask"].tolist()

    bid_series = pd.to_numeric(pd.Series(bids), errors="coerce")
    ask_series = pd.to_numeric(pd.Series(asks), errors="coerce")
    valid_bid = bid_series.notna()
    valid_ask = ask_series.notna()

    if valid_ask.any():
        fig.add_trace(
            go.Scatter(
                x=[times[i] for i in range(len(times)) if valid_ask.iloc[i]],
                y=ask_series[valid_ask],
                mode="lines+markers",
                name="Ask",
                line=dict(color=ORANGE, width=1.7),
                marker=dict(size=5),
                hovertemplate="%{x|%B %-d %Y · %I:%M:%S %p ET}<br>Ask $%{y:,.2f}<extra></extra>",
            )
        )
    if valid_bid.any():
        fig.add_trace(
            go.Scatter(
                x=[times[i] for i in range(len(times)) if valid_bid.iloc[i]],
                y=bid_series[valid_bid],
                mode="lines+markers",
                name="Bid",
                line=dict(color=BLUE, width=2.4),
                marker=dict(size=6),
                fill="tonexty" if valid_ask.any() and valid_bid.sum() == valid_ask.sum() else None,
                fillcolor="rgba(88,166,255,0.08)",
                customdata=[
                    format_money(
                        (float(value) - trade.entry_option_price) * 100.0 * trade.quantity - trade.entry_fee,
                        signed=True,
                    )
                    for value in bid_series[valid_bid]
                ],
                hovertemplate="%{x|%B %-d %Y · %I:%M:%S %p ET}<br>Bid $%{y:,.2f}<br>Gross P&L %{customdata}<extra></extra>",
            )
        )

    fig.add_hline(
        y=trade.initial_stop_option_price,
        line=dict(color=RED, width=1.2, dash="dot"),
        annotation_text=f"Initial stop {format_money(trade.initial_stop_option_price)}",
        annotation_position="bottom right",
        annotation_font=dict(color=RED, size=10),
    )
    if not marks_df.empty and "premium_stop_price" in marks_df.columns and marks_df["premium_stop_price"].notna().any():
        stops = marks_df.loc[marks_df["premium_stop_price"].notna(), ["marked_at_et", "premium_stop_price"]]
        fig.add_trace(
            go.Scatter(
                x=stops["marked_at_et"],
                y=stops["premium_stop_price"],
                mode="lines",
                name="Premium stop",
                line=dict(color=GOLD, width=2.0, dash="dash", shape="hv"),
                hovertemplate="%{x|%B %-d %Y · %I:%M:%S %p ET}<br>Premium stop $%{y:,.2f}<extra></extra>",
            )
        )
    elif trade.current_stop_option_price > trade.initial_stop_option_price + 0.004:
        fig.add_hline(
            y=trade.current_stop_option_price,
            line=dict(color=GOLD, width=2.0, dash="dash"),
            annotation_text=f"Locked stop {format_money(trade.current_stop_option_price)}",
            annotation_position="top right",
            annotation_font=dict(color=GOLD, size=10),
        )
    fig.add_hline(
        y=trade.entry_option_price,
        line=dict(color="rgba(230,237,243,0.35)", width=1, dash="dot"),
        annotation_text=f"Entry {format_money(trade.entry_option_price)}",
        annotation_position="top left",
        annotation_font=dict(color=TEXT, size=10),
    )
    fig.add_trace(
        go.Scatter(
            x=[opened],
            y=[trade.entry_option_price],
            mode="markers",
            name="Entry fill",
            marker=dict(symbol="triangle-up", size=14, color=GREEN, line=dict(color=TEXT, width=1)),
            hovertemplate=f"Entry ask {format_money(trade.entry_option_price)}<extra></extra>",
        )
    )
    if trade.closed_at is not None and trade.exit_option_price is not None:
        closed = _et_naive(trade.closed_at)
        fig.add_trace(
            go.Scatter(
                x=[closed],
                y=[trade.exit_option_price],
                mode="markers+text",
                text=["EXIT"],
                textposition="top center",
                name="Exit fill",
                marker=dict(symbol="triangle-down", size=14, color=RED, line=dict(color=TEXT, width=1)),
                textfont=dict(color=TEXT, size=10),
                hovertemplate=f"Exit bid {format_money(trade.exit_option_price)}<br>{escape(trade.exit_reason or 'Exit')}<extra></extra>",
            )
        )

    last_time = _et_naive(trade.closed_at) if trade.closed_at is not None else (max(times) if times else opened)
    x_end = last_time + timedelta(minutes=1)
    y_values = [
        float(value)
        for value in [
            *bid_series.dropna().tolist(),
            *ask_series.dropna().tolist(),
            trade.entry_option_price,
            trade.initial_stop_option_price,
            trade.current_stop_option_price,
        ]
        if value is not None
    ]
    y_min, y_max = min(y_values), max(y_values)
    pad = max(0.05, (y_max - y_min) * 0.14)
    open_pnl = trade.unrealized_pnl if trade.status == "OPEN" and trade.last_option_bid is not None else None
    pnl_text = (
        f"Open P&L {format_money(open_pnl, signed=True)}"
        if open_pnl is not None
        else ("Open trade" if trade.realized_pnl is None else f"Realized P&L {format_money(trade.realized_pnl, signed=True)}")
    )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=BG,
        plot_bgcolor=PANEL,
        font=dict(color=TEXT, family="-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif", size=11),
        title=dict(
            text=f"<b>Option execution</b>  ·  {escape(trade.option_symbol)}  ·  {pnl_text}",
            x=0.01,
            xanchor="left",
            y=0.97,
            font=dict(size=15, color=TEXT),
        ),
        height=380,
        margin=dict(l=60, r=24, t=58, b=45),
        hovermode="x unified",
        dragmode="zoom",
        legend=dict(orientation="h", x=0.01, y=1.08, bgcolor="rgba(13,17,23,0.55)", font=dict(size=10)),
        xaxis=dict(
            range=[opened - timedelta(seconds=30), x_end],
            gridcolor=GRID,
            linecolor="rgba(139,148,158,0.30)",
            tickformat="%I:%M %p",
            title="Eastern Time",
        ),
        yaxis=dict(
            range=[max(0, y_min - pad), y_max + pad],
            gridcolor=GRID,
            linecolor="rgba(139,148,158,0.30)",
            tickprefix="$",
            tickformat=".2f",
            side="right",
            title="Option premium",
        ),
    )
    return fig


def _resample_candles(raw: pd.DataFrame, target_minutes: int, source_minutes: int) -> pd.DataFrame:
    if raw.empty:
        return raw
    frame = raw[["datetime", "datetime_et", "open", "high", "low", "close", "volume"]].copy()
    if target_minutes == source_minutes:
        return frame.sort_values("datetime_et").reset_index(drop=True)

    pieces: list[pd.DataFrame] = []
    for _, day in frame.groupby(frame["datetime_et"].dt.date, sort=True):
        local = day.set_index("datetime_et").sort_index()
        resampled = local.resample(
            f"{target_minutes}min",
            origin="start_day",
            offset="9h30min",
            label="left",
            closed="left",
        ).agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        resampled = resampled.dropna(subset=["open", "high", "low", "close"]).reset_index()
        pieces.append(resampled)
    if not pieces:
        return frame.iloc[0:0].copy()
    output = pd.concat(pieces, ignore_index=True)
    output["datetime"] = pd.to_datetime(output["datetime_et"]).dt.tz_localize(ET).dt.tz_convert("UTC")
    return output.sort_values("datetime_et").reset_index(drop=True)


def _add_review_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    output = frame.copy()
    output["ema9"] = output["close"].ewm(span=9, adjust=False).mean()
    output["ema20"] = output["close"].ewm(span=20, adjust=False).mean()
    output["sma50"] = output["close"].rolling(window=50, min_periods=1).mean()
    output["sma200"] = output["close"].rolling(window=200, min_periods=1).mean()
    eastern_date = output["datetime_et"].dt.date
    typical = (output["high"] + output["low"] + output["close"]) / 3.0
    cumulative_volume = output["volume"].groupby(eastern_date).cumsum().replace(0, pd.NA)
    output["vwap"] = (typical * output["volume"]).groupby(eastern_date).cumsum() / cumulative_volume
    return output


def _add_selected_trade_markers(fig: go.Figure, trade: PaperTrade) -> None:
    opened = _et_naive(trade.opened_at)
    entry_y = trade.entry_underlying_price
    entry_color = GREEN if trade.side == "CALL" else RED
    entry_symbol = "triangle-up" if trade.side == "CALL" else "triangle-down"
    fig.add_trace(
        go.Scatter(
            x=[opened],
            y=[entry_y],
            mode="markers+text",
            name="Entry",
            text=[f"BUY {trade.side} · T#{trade.id}"],
            textposition="bottom center" if trade.side == "CALL" else "top center",
            marker=dict(symbol=entry_symbol, size=16, color=entry_color, line=dict(color=TEXT, width=1.2)),
            textfont=dict(color=TEXT, size=10),
            hovertemplate=(
                f"Trade #{trade.id} · BUY {trade.side}<br>QQQ {format_money(entry_y)}<br>"
                f"{escape(trade.option_symbol)}<br>{trade.quantity} contracts · Option ask {format_money(trade.entry_option_price)}<extra></extra>"
            ),
        ),
        row=1,
        col=1,
    )
    if trade.closed_at is not None and trade.exit_underlying_price is not None:
        closed = _et_naive(trade.closed_at)
        pnl = "—" if trade.realized_pnl is None else format_money(trade.realized_pnl, signed=True)
        fig.add_trace(
            go.Scatter(
                x=[closed],
                y=[trade.exit_underlying_price],
                mode="markers+text",
                name="Exit",
                text=[f"SELL · T#{trade.id}"],
                textposition="top center",
                marker=dict(symbol="x", size=14, color=ORANGE, line=dict(color=TEXT, width=1.2)),
                textfont=dict(color=TEXT, size=10),
                hovertemplate=(
                    f"Trade #{trade.id} · SELL<br>QQQ {format_money(trade.exit_underlying_price)}<br>"
                    f"Option bid {format_money(trade.exit_option_price)}<br>P&L {pnl}<br>{escape(trade.exit_reason or 'Exit')}<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )


def _add_all_trade_markers(
    fig: go.Figure,
    trades: list[dict[str, Any]],
    selected_trade_id: int,
    range_start: datetime,
    range_end: datetime,
) -> None:
    entries: dict[str, list[dict[str, Any]]] = {"CALL": [], "PUT": []}
    exits: list[dict[str, Any]] = []
    for item in trades:
        try:
            trade_id = int(item.get("id") or 0)
            if trade_id == selected_trade_id:
                continue
            opened = _et_naive(datetime.fromisoformat(str(item["opened_at"])))
            if range_start <= opened <= range_end:
                side = str(item.get("side") or "CALL").upper()
                entries.setdefault(side, []).append({**item, "time": opened})
            if item.get("closed_at") and item.get("exit_underlying_price") is not None:
                closed = _et_naive(datetime.fromisoformat(str(item["closed_at"])))
                if range_start <= closed <= range_end:
                    exits.append({**item, "time": closed})
        except (KeyError, TypeError, ValueError):
            continue

    for side, color, symbol in (("CALL", GREEN, "triangle-up"), ("PUT", RED, "triangle-down")):
        rows = entries.get(side, [])
        if not rows:
            continue
        custom = [
            [
                int(row.get("id") or 0),
                str(row.get("option_symbol") or ""),
                int(row.get("quantity") or 0),
                format_money(row.get("entry_option_price")),
            ]
            for row in rows
        ]
        fig.add_trace(
            go.Scatter(
                x=[row["time"] for row in rows],
                y=[float(row.get("entry_underlying_price") or 0.0) for row in rows],
                mode="markers",
                name=f"All {side} buys",
                marker=dict(symbol=symbol, size=11, color=color, line=dict(color=TEXT, width=0.8)),
                customdata=custom,
                hovertemplate=(
                    f"Trade #%{{customdata[0]}} · BUY {side}<br>QQQ $%{{y:,.2f}}<br>"
                    "%{customdata[1]}<br>%{customdata[2]} contracts · Option %{customdata[3]}<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )

    if exits:
        custom = [
            [
                int(row.get("id") or 0),
                str(row.get("side") or ""),
                format_money(row.get("exit_option_price")),
                format_money(row.get("realized_pnl"), signed=True),
                str(row.get("exit_reason") or "Exit"),
            ]
            for row in exits
        ]
        fig.add_trace(
            go.Scatter(
                x=[row["time"] for row in exits],
                y=[float(row.get("exit_underlying_price") or 0.0) for row in exits],
                mode="markers",
                name="All sells",
                marker=dict(symbol="x", size=11, color=ORANGE, line=dict(color=TEXT, width=0.8)),
                customdata=custom,
                hovertemplate=(
                    "Trade #%{customdata[0]} · SELL %{customdata[1]}<br>QQQ $%{y:,.2f}<br>"
                    "Option bid %{customdata[2]}<br>P&L %{customdata[3]}<br>%{customdata[4]}<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )


def _add_structure_trace(fig: go.Figure, trade: PaperTrade, marks_df: pd.DataFrame) -> None:
    if not marks_df.empty and "structure_exit_price" in marks_df.columns and marks_df["structure_exit_price"].notna().any():
        structure = marks_df.loc[marks_df["structure_exit_price"].notna(), ["marked_at_et", "structure_exit_price"]]
        fig.add_trace(
            go.Scatter(
                x=structure["marked_at_et"],
                y=structure["structure_exit_price"],
                mode="lines",
                name="5m structure exit",
                line=dict(color=RED, width=1.8, dash="dash", shape="hv"),
                hovertemplate="%{x|%B %-d %Y · %I:%M %p ET}<br>Structure exit $%{y:,.2f}<extra></extra>",
            ),
            row=1,
            col=1,
        )
    elif trade.structure_exit_price is not None:
        fig.add_hline(
            y=trade.structure_exit_price,
            line=dict(color=RED, width=1.8, dash="dash"),
            annotation_text=f"5m exit {format_money(trade.structure_exit_price)}",
            annotation_position="bottom right",
            annotation_font=dict(color=RED, size=10),
            row=1,
            col=1,
        )


def _line_trace(frame: pd.DataFrame, column: str, name: str, color: str, width: float) -> go.Scatter:
    return go.Scatter(
        x=frame["datetime_et"],
        y=frame[column],
        mode="lines",
        name=name,
        line=dict(color=color, width=width),
        hovertemplate=f"%{{x|%B %-d %Y · %I:%M %p ET}}<br>{name} %{{y:,.2f}}<extra></extra>",
    )


def _style_axes(fig: go.Figure, range_start: datetime, range_end: datetime, *, multi_day: bool) -> None:
    tickformat = "%b %d<br>%I:%M %p" if multi_day else "%I:%M %p"
    rangebreaks = [dict(bounds=["sat", "mon"]), dict(bounds=[16, 9.5], pattern="hour")] if multi_day else []
    fig.update_xaxes(
        range=[range_start, range_end],
        gridcolor=GRID,
        linecolor="rgba(139,148,158,0.30)",
        tickformat=tickformat,
        rangebreaks=rangebreaks,
        showspikes=True,
        spikecolor="rgba(230,237,243,0.35)",
        spikethickness=1,
        spikesnap="cursor",
    )
    fig.update_yaxes(
        gridcolor=GRID,
        linecolor="rgba(139,148,158,0.30)",
        showspikes=True,
        spikecolor="rgba(230,237,243,0.25)",
        spikethickness=1,
    )
    fig.update_xaxes(title_text="Eastern Time", row=2, col=1)


def _marks_frame(marks: list[dict[str, Any]]) -> pd.DataFrame:
    frame = pd.DataFrame(marks).copy()
    if frame.empty:
        return frame
    frame["marked_at"] = pd.to_datetime(frame["marked_at"], utc=True)
    frame["marked_at_et"] = frame["marked_at"].dt.tz_convert(ET).dt.tz_localize(None)
    for column in [
        "qqq_price",
        "option_bid",
        "option_ask",
        "qqq_vwap_1m",
        "qqq_ema9_1m",
        "qqq_ema20_1m",
        "structure_reference_price",
        "structure_exit_price",
        "premium_stop_price",
    ]:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.sort_values("marked_at_et").reset_index(drop=True)


def _latest_review_time(marks_df: pd.DataFrame, fallback: datetime) -> datetime:
    if marks_df.empty or "marked_at_et" not in marks_df.columns:
        return fallback
    value = marks_df["marked_at_et"].max()
    return fallback if pd.isna(value) else value.to_pydatetime()


def _held_minutes(trade: PaperTrade) -> int:
    end = _utc(trade.closed_at) if trade.closed_at is not None else datetime.now(timezone.utc)
    return max(0, int((end - _utc(trade.opened_at)).total_seconds() / 60))


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _et_naive(value: datetime | None) -> datetime:
    return pd.Timestamp(_utc(value)).tz_convert(ET).tz_localize(None).to_pydatetime()


def _plotly_config() -> dict[str, Any]:
    return {
        "displaylogo": False,
        "responsive": True,
        "scrollZoom": True,
        "modeBarButtonsToRemove": ["lasso2d", "select2d"],
        "toImageButtonOptions": {"format": "png", "filename": "latino_market_club_trade_review", "scale": 2},
    }


def plotly_config() -> dict[str, Any]:
    """Public config for Streamlit chart rendering."""
    return _plotly_config()
