from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ..formatting import format_money, format_number, format_percent, format_score, human_date, human_datetime
from ..market_clock import as_eastern
from ..storage import Database


def render_research_lab(database: Database) -> None:
    st.markdown("### Research Lab")
    st.caption(
        "Records every decision cycle, replays only what the bot had seen at that moment, "
        "and labels missed opportunities after the future window has passed. Research labels never feed the live decision."
    )
    dates = database.opportunity_dates()
    if not dates:
        st.info(
            "No research sessions have been recorded yet. Start the paper agent tomorrow and this page will build the decision log automatically. "
            "Replay begins with sessions recorded by v1.2.1; it cannot reconstruct earlier days."
        )
        return

    selected_date = st.selectbox("Trading session", dates, index=0, format_func=human_date, key="research_date")
    rows = database.opportunities_for_date(selected_date)
    if not rows:
        st.info("No decision observations were found for this session.")
        return
    frame = _frame(rows)
    summary = database.opportunity_summary(selected_date)
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Observations", int(summary.get("observations") or 0))
    m2.metric("Managed entries", int(summary.get("entered") or 0))
    m3.metric("Shadow entries", int(summary.get("shadow_entries") or 0))
    m4.metric("Armed / rejected", int(summary.get("armed") or 0) + int(summary.get("rejected") or 0))
    m5.metric("Re-entry blocks", int(summary.get("reentry_attempts") or 0))
    m6.metric("Session range", f"{format_money(frame['QQQ'].min())}–{format_money(frame['QQQ'].max())}")
    latest = frame.iloc[-1]
    st.caption(
        f"Baseline identity: app {latest['App version'] or 'unknown'} · profile {latest['Active profile']} · "
        f"config {latest['Config hash'] or 'not recorded'}"
    )

    shadow_tab, decision_tab, replay_tab, missed_tab, export_tab = st.tabs(
        ["Managed vs shadow", "Decision log", "Recorded session replay", "Missed opportunities", "Export"]
    )
    with shadow_tab:
        _render_shadow_comparison(database, selected_date)
    with decision_tab:
        _render_decision_log(database, frame)
    with replay_tab:
        _render_replay(database, frame, selected_date)
    with missed_tab:
        _render_missed(database, selected_date)
    with export_tab:
        _render_export(frame, selected_date)


def _render_shadow_comparison(database: Database, selected_date: str) -> None:
    st.caption(
        "Managed paper execution remains controlled: one open position, a 5-minute cooldown, "
        "same-setup reset requirement, and a 25-entry daily ceiling. Shadow execution has no daily count cap, "
        "never places broker orders, and records one trade per unique setup episode."
    )
    managed = database.paper_performance_for_date(selected_date)
    shadow = database.shadow_performance(selected_date)
    shadow_rows = database.shadow_trades_for_date(selected_date)

    st.markdown("#### Session comparison")
    left, right = st.columns(2)
    with left:
        st.markdown("**Managed paper trades**")
        a1, a2, a3 = st.columns(3)
        a1.metric("Closed", int(managed.get("closed_trades") or 0))
        a2.metric("Win rate", format_percent(float(managed.get('win_rate') or 0), digits=1))
        a3.metric("P&L", format_money(float(managed.get('total_pnl') or 0), signed=True))
        a4, a5 = st.columns(2)
        a4.metric("Expectancy", format_money(float(managed.get('expectancy') or 0), signed=True))
        pf = managed.get("profit_factor")
        a5.metric("Profit factor", "—" if pf is None else f"{float(pf):.2f}")
    with right:
        st.markdown("**Unlimited shadow opportunities**")
        b1, b2, b3 = st.columns(3)
        b1.metric("Recorded", len(shadow_rows))
        b2.metric("Closed", int(shadow.get("closed_trades") or 0))
        b3.metric("Win rate", format_percent(float(shadow.get('win_rate') or 0), digits=1))
        b4, b5 = st.columns(2)
        b4.metric("Shadow P&L", format_money(float(shadow.get('total_pnl') or 0), signed=True))
        b5.metric("Expectancy", format_money(float(shadow.get('expectancy') or 0), signed=True))

    if not shadow_rows:
        st.info("No shadow setup episodes have been recorded for this session yet.")
        return

    frame = pd.DataFrame(shadow_rows)
    frame["opened_at"] = pd.to_datetime(frame["opened_at"], utc=True, errors="coerce").dt.tz_convert("America/New_York")
    frame["closed_at"] = pd.to_datetime(frame["closed_at"], utc=True, errors="coerce").dt.tz_convert("America/New_York")
    frame["Opened"] = frame["opened_at"].map(lambda value: human_datetime(value, include_seconds=True))
    frame["Closed"] = frame["closed_at"].map(lambda value: human_datetime(value, include_seconds=True))
    frame = frame.rename(columns={
        "id": "ID", "status": "Status", "side": "Side", "setup_name": "Setup",
        "regime_name": "Regime", "option_symbol": "Contract", "entry_option_price": "Entry ask",
        "exit_option_price": "Exit bid", "realized_pnl": "P&L", "exit_reason": "Exit reason",
        "highest_option_bid": "MFE bid", "lowest_option_bid": "MAE bid",
    })
    st.dataframe(
        frame[["ID", "Opened", "Closed", "Status", "Side", "Setup", "Regime", "Contract",
               "Entry ask", "Exit bid", "MFE bid", "MAE bid", "P&L", "Exit reason"]],
        hide_index=True, width="stretch", height=420,
    )

    breakdown = database.shadow_breakdown(selected_date)
    if breakdown:
        st.markdown("#### Shadow results by setup and market regime")
        st.dataframe(pd.DataFrame(breakdown), hide_index=True, width="stretch")


def _render_decision_log(database: Database, frame: pd.DataFrame) -> None:
    f1, f2, f3, f4, f5 = st.columns(5)
    states = sorted(frame["State"].dropna().unique().tolist())
    sides = sorted(frame["Side"].dropna().unique().tolist())
    regimes = sorted(frame["Regime"].dropna().unique().tolist())
    setups = sorted(frame["Best setup"].dropna().unique().tolist())
    classes = sorted(frame["Opportunity class"].dropna().unique().tolist())
    selected_states = f1.multiselect("State", states, default=states, key="research_states")
    selected_sides = f2.multiselect("Side", sides, default=sides, key="research_sides")
    selected_regimes = f3.multiselect("Regime", regimes, default=regimes, key="research_regimes")
    selected_setups = f4.multiselect("Best setup", setups, default=setups, key="research_setups")
    selected_classes = f5.multiselect("Opportunity class", classes, default=classes, key="research_classes")

    filtered = frame[
        frame["State"].isin(selected_states)
        & frame["Side"].isin(selected_sides)
        & frame["Regime"].isin(selected_regimes)
        & frame["Best setup"].isin(selected_setups)
        & frame["Opportunity class"].isin(selected_classes)
    ].copy()
    columns = [
        "ID", "Time ET", "QQQ", "State", "Side", "Grade", "Call score", "Put score",
        "Regime", "Best setup", "Setup state", "Setup score", "Opportunity class",
        "Paper action", "Shadow action", "Re-entry attempt", "Active profile", "Config hash", "15m MFE %", "15m return %",
    ]
    st.dataframe(filtered[columns], hide_index=True, width="stretch", height=480)
    if filtered.empty:
        return

    choices = filtered["ID"].astype(int).tolist()[::-1]
    selected_id = st.selectbox(
        "Inspect one decision",
        choices,
        format_func=lambda value: _decision_label(filtered, value),
        key="research_decision_id",
    )
    detail = database.opportunity_detail(int(selected_id))
    if detail is not None:
        _render_detail(detail)


def _render_replay(database: Database, frame: pd.DataFrame, selected_date: str) -> None:
    st.caption(
        "The replay chart stops at the selected observation. Hindsight is hidden by default so you can review what the bot knew without future leakage."
    )
    # Streamlit sliders require min_value < max_value. During startup the
    # recorder may have only one observation, so render that point directly
    # instead of constructing an invalid 0-to-0 slider.
    if len(frame) == 1:
        index = 0
        st.caption("Replay will become scrollable after the next observation is recorded.")
    else:
        index = st.slider(
            "Replay position",
            min_value=0,
            max_value=len(frame) - 1,
            value=len(frame) - 1,
            step=1,
            key=f"replay_{selected_date}",
        )
    visible = frame.iloc[: index + 1].copy()
    current = visible.iloc[-1]
    figure = go.Figure()
    figure.add_trace(
        go.Scatter(
            x=visible["Observed at"],
            y=visible["QQQ"],
            mode="lines",
            name="QQQ sampled price",
            hovertemplate="%{x|%B %-d %Y · %I:%M:%S %p ET}<br>QQQ $%{y:,.2f}<extra></extra>",
        )
    )
    for state, symbol in (("ENTERED", "triangle-up"), ("EXITED", "triangle-down"), ("ARMED", "circle")):
        marked = visible[visible["State"] == state]
        if not marked.empty:
            figure.add_trace(
                go.Scatter(
                    x=marked["Observed at"], y=marked["QQQ"], mode="markers", name=state,
                    marker={"symbol": symbol, "size": 9},
                    customdata=marked[["Side", "Best setup"]].to_numpy(),
                    hovertemplate="%{x|%B %-d %Y · %I:%M:%S %p ET}<br>QQQ $%{y:,.2f}<br>%{customdata[0]} · %{customdata[1]}<extra></extra>",
                )
            )
    figure.update_layout(
        height=440,
        margin={"l": 25, "r": 15, "t": 20, "b": 25},
        xaxis_title="Eastern Time",
        yaxis_title="QQQ",
        hovermode="x unified",
        legend={"orientation": "h"},
    )
    st.plotly_chart(figure, width="stretch", config={"displaylogo": False, "scrollZoom": True})

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Replay time", current["Time ET"])
    c2.metric("Bot state", current["State"], current["Side"])
    c3.metric("Market regime", current["Regime"], format_percent(current['Regime confidence'], digits=0))
    c4.metric("Best setup", current["Best setup"], f"{current['Setup state']} · {current['Setup score']:.0f}/100")
    st.info(str(current.get("Paper message") or "No paper-engine message recorded."))

    show_hindsight = st.toggle("Show hindsight for this observation", value=False, key=f"hindsight_{selected_date}")
    if show_hindsight:
        h1, h2, h3, h4 = st.columns(4)
        for column, metric, container in (
            ("5m MFE %", "5-minute best move", h1),
            ("10m MFE %", "10-minute best move", h2),
            ("15m MFE %", "15-minute best move", h3),
            ("30m MFE %", "30-minute best move", h4),
        ):
            value = current[column]
            container.metric(metric, "Pending" if pd.isna(value) else format_percent(value, signed=True, digits=3))

    detail = database.opportunity_detail(int(current["ID"]))
    if detail is not None:
        with st.expander("What the bot saw at this point", expanded=False):
            _render_detail(detail, compact=True)


def _render_missed(database: Database, selected_date: str) -> None:
    st.caption(
        "A missed opportunity means the bot did not enter at that observation and QQQ later moved in the indicated direction. "
        "This is an underlying-price research label, not historical option P&L. Consecutive rows can describe the same market move."
    )
    c1, c2 = st.columns(2)
    horizon = c1.selectbox("Forward window", [5, 10, 15, 30], index=2, format_func=lambda value: f"{value} minutes")
    minimum_mfe = c2.number_input(
        "Minimum favorable QQQ move (%)", min_value=0.01, max_value=5.0, value=0.20, step=0.05, format="%.2f"
    )
    rows = database.missed_opportunities(
        selected_date, horizon_minutes=int(horizon), minimum_mfe_percent=float(minimum_mfe)
    )
    if not rows:
        st.info("No completed missed-opportunity labels match these filters yet.")
        return
    frame = pd.DataFrame(rows)
    frame["Time ET"] = frame["observed_at"].map(_format_et_text)
    frame = frame.rename(
        columns={
            "id": "ID", "qqq_price": "QQQ", "decision_state": "State",
            "opportunity_side": "Side", "grade": "Grade", "call_alignment": "Call score",
            "put_alignment": "Put score", "best_setup": "Best setup",
            "best_setup_state": "Setup state", "regime_name": "Regime",
            "future_return": "End return %", "future_mfe": "Best move %", "future_mae": "Worst move %",
        }
    )
    columns = [
        "ID", "Time ET", "QQQ", "State", "Side", "Grade", "Call score", "Put score",
        "Regime", "Best setup", "Setup state", "Best move %", "Worst move %", "End return %",
    ]
    st.dataframe(frame[columns], hide_index=True, width="stretch", height=460)
    st.caption(
        "Use this list to find recurring false negatives. A large favorable move does not automatically mean the rejected entry was safe; review the adverse move and chart context too."
    )


def _render_export(frame: pd.DataFrame, selected_date: str) -> None:
    st.download_button(
        "Download complete decision log CSV",
        data=frame.to_csv(index=False).encode("utf-8"),
        file_name=f"agent-decision-log-{selected_date}.csv",
        mime="text/csv",
        width="stretch",
    )
    st.caption(
        "The CSV includes the decision state, scores, setup, regime, and completed 5/10/15/30-minute outcome labels. "
        "Detailed JSON context remains stored in the local SQLite database."
    )


def _frame(rows: list[dict[str, object]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    observed = pd.to_datetime(frame["observed_at"], utc=True, errors="coerce")
    frame["Observed at"] = observed.dt.tz_convert("America/New_York")
    frame["Observed"] = frame["Observed at"].map(lambda value: human_datetime(value, include_seconds=True))
    frame["Time ET"] = frame["Observed"]
    frame = frame.rename(
        columns={
            "id": "ID", "qqq_price": "QQQ", "decision_state": "State",
            "opportunity_side": "Side", "grade": "Grade", "confidence": "Confidence",
            "call_alignment": "Call score", "put_alignment": "Put score",
            "selected_contract": "Selected contract", "selected_setup": "Selected setup",
            "best_setup": "Best setup", "best_setup_state": "Setup state",
            "best_setup_score": "Setup score", "regime_name": "Regime",
            "regime_confidence": "Regime confidence", "paper_action": "Paper action",
            "paper_message": "Paper message", "open_trade_id": "Trade ID",
            "opportunity_class": "Opportunity class", "shadow_action": "Shadow action",
            "shadow_trade_ids_json": "Shadow trade IDs", "reentry_attempt": "Re-entry attempt",
            "app_version": "App version", "active_profile": "Active profile", "config_hash": "Config hash",
            "future_return_5m": "5m return %", "future_mfe_5m": "5m MFE %", "future_mae_5m": "5m MAE %",
            "future_return_10m": "10m return %", "future_mfe_10m": "10m MFE %", "future_mae_10m": "10m MAE %",
            "future_return_15m": "15m return %", "future_mfe_15m": "15m MFE %", "future_mae_15m": "15m MAE %",
            "future_return_30m": "30m return %", "future_mfe_30m": "30m MFE %", "future_mae_30m": "30m MAE %",
        }
    )
    for name in ("Best setup", "Setup state", "Regime", "Side", "State", "Opportunity class", "Shadow action", "App version", "Active profile", "Config hash"):
        frame[name] = frame[name].fillna("NONE").astype(str)
    return frame


def _decision_label(frame: pd.DataFrame, opportunity_id: int) -> str:
    row = frame[frame["ID"] == opportunity_id].iloc[0]
    return f"#{opportunity_id} · {row['Time ET']} · {row['State']} · {row['Side']} · {row['Best setup']}"


def _render_detail(detail: dict[str, object], compact: bool = False) -> None:
    reasons = _loads(detail.get("reasons_json"), [])
    blockers = _loads(detail.get("blockers_json"), [])
    hard_failures = _loads(detail.get("hard_failures_json"), [])
    setups = _loads(detail.get("setup_assessments_json"), [])
    indicators = _loads(detail.get("indicators_json"), {})
    market = _loads(detail.get("market_json"), {})
    gex = _loads(detail.get("gex_json"), {})
    option = _loads(detail.get("option_json"), {})

    c1, c2, c3 = st.columns(3)
    c1.write("**Decision reasons**")
    c1.write("\n".join(f"• {item}" for item in reasons) or "None")
    c2.write("**Blockers**")
    c2.write("\n".join(f"• {item}" for item in blockers) or "None")
    c3.write("**Hard failures**")
    c3.write("\n".join(f"• {item}" for item in hard_failures) or "None")
    if setups:
        setup_frame = pd.DataFrame(setups)
        columns = [name for name in ["display_name", "side", "state", "score", "reason", "waiting_for", "trigger_detail"] if name in setup_frame.columns]
        st.dataframe(setup_frame[columns], hide_index=True, width="stretch")
    if not compact:
        with st.expander("Indicators and structures"):
            st.json({"indicators": indicators, "market": market}, expanded=False)
        with st.expander("GEX and option context"):
            st.json({"gex": gex, "option": option}, expanded=False)


def _loads(value: object, default: Any) -> Any:
    if value is None:
        return default
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _format_et_text(value: object) -> str:
    try:
        timestamp = datetime.fromisoformat(str(value))
        return human_datetime(as_eastern(timestamp), include_seconds=True)
    except (TypeError, ValueError):
        return str(value)
