from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from ..config_center import (
    CONFIG_NAMES,
    apply_profile,
    delete_profile,
    export_profile_bytes,
    import_profile_bytes,
    list_profiles,
    load_bundle,
    load_factory_bundle,
    load_profile,
    profile_document,
    save_bundle,
    save_profile,
    validate_bundle,
)


def render_configuration_center(
    *,
    project_root: Path,
    database: Any,
    bundle: dict[str, dict[str, Any]],
) -> None:
    active_profile = database.get_state("active_config_profile", "Custom") or "Custom"
    simulation = bundle["simulation"]
    strategy = bundle["strategy"]

    st.markdown("### Configuration Center")
    st.caption("Simple Mode contains the controls you will normally touch. Advanced Mode keeps every deeper setting available without crowding the screen.")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Active profile", active_profile)
    c2.metric("Contracts", int(simulation.get("contracts_per_trade", 2)))
    c3.metric("Structure brain", "ON")
    c4.metric("Defense engine", "ON" if simulation.get("defense_engine_enabled", True) else "OFF")

    _render_simple_mode(project_root, database, bundle)

    with st.expander("Show Advanced Settings", expanded=False):
        profile_tab, trading_tab, entry_tab, options_tab, exit_tab, regime_tab, gex_data_tab, advanced_tab = st.tabs(
            ["Profiles", "Trading & risk", "Entry & scoring", "Options", "Exits & profit lock", "Regime, setups & defense", "GEX & data", "Raw JSON"]
        )
        with profile_tab:
            _render_profiles(project_root, database, bundle, active_profile)
        with trading_tab:
            _render_trading_form(project_root, database, bundle)
        with entry_tab:
            _render_entry_form(project_root, database, bundle)
        with options_tab:
            _render_options_form(project_root, database, bundle)
        with exit_tab:
            _render_exit_form(project_root, database, bundle)
        with regime_tab:
            _render_regime_defense_form(project_root, database, bundle)
        with gex_data_tab:
            _render_gex_data_form(project_root, database, bundle)
        with advanced_tab:
            _render_advanced_json(project_root, database, bundle)



def _render_simple_mode(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    risk = bundle["risk"]
    simulation = bundle["simulation"]
    strategy = bundle["strategy"]
    setup_flags = strategy.get("entry_setups", {})

    st.markdown("#### Simple Mode")
    st.info(
        f"{int(simulation.get('contracts_per_trade', 2))} contracts · {int(simulation.get('managed_daily_trade_limit', 25))}-trade safety ceiling (not a target) · "
        f"unlimited research shadow episodes · "
        f"25% initial premium stop · 15m/5m structure brain + 2m/1m execution"
    )
    st.caption("Quality over quantity: zero trades is a valid day when no A+ setup appears. These are the controls most likely to matter in normal use. Deeper tuning remains under Show Advanced Settings. GEX is context only and cannot veto a trade.")

    with st.form("simple_configuration_form"):
        st.markdown("##### Position and limits")
        a1, a2, a3, a4 = st.columns(4)
        contracts = a1.number_input("Contracts per trade", 1, 20, int(simulation.get("contracts_per_trade", 2)), 1, help="Recommended: 2 simulated contracts.")
        managed_limit = a2.number_input("Managed daily limit", 1, 100, int(simulation.get("managed_daily_trade_limit", 25)), 1, help="Safety ceiling only—not a quota or target. The bot should take zero trades if no A+ setup appears. Shadow research remains unlimited.")
        shadow_enabled = a3.checkbox("Unlimited shadow research", bool(simulation.get("shadow_execution_enabled", True)), help="Records one simulated trade per unique setup episode without consuming the managed trade count.")
        max_risk = a4.number_input("Maximum risk per trade ($)", 1.0, 10000.0, float(risk.get("max_risk_per_trade_dollars", 200)), 10.0)
        b1, b2, b3 = st.columns(3)
        daily_loss = b1.number_input("Daily loss shutdown ($)", 1.0, 50000.0, float(risk.get("max_daily_loss_dollars", 300)), 25.0)
        consecutive_enabled = b2.checkbox(
            "Enable daily consecutive-loss stop",
            bool(risk.get("consecutive_loss_shutdown_enabled", True)),
            help="Counts only losses from the current Eastern trading day and resets automatically the next trading day.",
        )
        consecutive = b3.number_input("Stop after daily consecutive losses", 1, 20, int(risk.get("max_consecutive_losses", 3)), 1)

        st.markdown("##### Tactical entry patterns (one must trigger)")
        c1, c2, c3, c4 = st.columns(4)
        ema_enabled = c1.checkbox("EMA Pullback", bool(setup_flags.get("EMA_PULLBACK", True)), help="Trend first, momentum reset, then 1m confirmation.")
        vwap_enabled = c2.checkbox("VWAP Reclaim / Rejection", bool(setup_flags.get("VWAP_RECLAIM", True)))
        breakout_enabled = c3.checkbox("Breakout & Retest", bool(setup_flags.get("BREAKOUT_RETEST", True)))
        failed_retest_enabled = c4.checkbox("Failed Retest Continuation", bool(setup_flags.get("FAILED_RETEST_CONTINUATION", True)), help="A bounce/retest fails and the dominant trend resumes.")
        c5, c6, c7 = st.columns(3)
        opening_range_enabled = c5.checkbox("Opening Range Retest", bool(setup_flags.get("OPENING_RANGE_RETEST", True)))
        squeeze_enabled = c6.checkbox("Squeeze Release", bool(setup_flags.get("SQUEEZE_RELEASE", True)), help="Bollinger/Keltner compression releases with trend, volume and expansion.")
        level_enabled = c7.checkbox("Higher-Timeframe Level Rejection", bool(setup_flags.get("LEVEL_REJECTION", True)))

        st.markdown("##### Stops and gain protection")
        d1, d2, d3, d4 = st.columns(4)
        initial_stop = d1.number_input("Initial premium stop (%)", 1.0, 95.0, float(simulation.get("premium_stop_percent", 0.25)) * 100.0, 1.0)
        defense_enabled = d2.checkbox("Use 1m/2m/5m defense", bool(simulation.get("defense_engine_enabled", True)), help="Tightens protection when the active trend deteriorates.")
        defense_exit = d3.checkbox("Allow defense exit", bool(simulation.get("defense_exit_enabled", True)), help="Allows an early simulated exit when multi-timeframe deterioration becomes extreme.")
        structure_enabled = d4.checkbox("Use confirmed 5m structure exit", bool(simulation.get("structure_exit_enabled", True)))

        st.markdown("##### Profit-lock ladder")
        st.caption("Trigger R = maximum progress reached. Lock R = minimum profit protected by the premium stop.")
        ladder = simulation.get("profit_lock_ladder", [])
        ladder_rows = []
        for row in ladder:
            action = "Breakeven" if row.get("lock") == "fee_adjusted_breakeven" else "Lock R"
            ladder_rows.append({"Enabled": bool(row.get("enabled", True)), "Trigger R": float(row.get("trigger_r", 0)), "Action": action, "Lock R": float(row.get("lock_r", 0))})
        edited_ladder = st.data_editor(
            pd.DataFrame(ladder_rows),
            num_rows="dynamic",
            hide_index=True,
            width="stretch",
            column_config={
                "Enabled": st.column_config.CheckboxColumn(),
                "Trigger R": st.column_config.NumberColumn(min_value=0.01, step=0.1),
                "Action": st.column_config.SelectboxColumn(options=["Breakeven", "Lock R"]),
                "Lock R": st.column_config.NumberColumn(min_value=0.0, step=0.1),
            },
            key="simple_profit_ladder",
        )
        submitted = st.form_submit_button("Save Quick Settings", type="primary", width="stretch")

    if submitted:
        updated = deepcopy(bundle)
        rows = []
        for _, row in edited_ladder.fillna(0).iterrows():
            if float(row.get("Trigger R", 0)) <= 0:
                continue
            action = str(row.get("Action", "Lock R"))
            rows.append({
                "enabled": bool(row.get("Enabled", True)),
                "trigger_r": float(row.get("Trigger R", 0)),
                "lock": "fee_adjusted_breakeven" if action == "Breakeven" else "lock_r",
                "lock_r": 0.0 if action == "Breakeven" else float(row.get("Lock R", 0)),
            })
        rows.sort(key=lambda item: item["trigger_r"])
        updated["simulation"].update({
            "contracts_per_trade": int(contracts),
            "managed_daily_trade_limit": int(managed_limit),
            "normal_daily_trade_limit": int(managed_limit),
            "extended_daily_trade_limit": int(managed_limit),
            "shadow_execution_enabled": bool(shadow_enabled),
            "same_setup_reentry_requires_reset": True,
            "same_direction_reentry_requires_reset": True,
            "extended_trading_requires_positive_daily_pnl": False,
            "extended_trading_requires_strong_setup": False,
            "premium_stop_percent": float(initial_stop) / 100.0,
            "defense_engine_enabled": bool(defense_enabled),
            "defense_exit_enabled": bool(defense_exit),
            "structure_exit_enabled": bool(structure_enabled),
            "profit_lock_ladder": rows,
            "profit_lock_enabled": True,
            "trend_follow_entry_enabled": True,
            "trend_follow_min_aligned_timeframes": 2,
            "entry_library_enabled": True,
        })
        updated["risk"].update({
            "max_contracts_per_trade": max(int(contracts), int(updated["risk"].get("max_contracts_per_trade", contracts))),
            "max_trades_per_day": int(managed_limit),
            "max_risk_per_trade_dollars": float(max_risk),
            "max_daily_loss_dollars": float(daily_loss),
            "max_consecutive_losses": int(consecutive),
            "consecutive_loss_shutdown_enabled": bool(consecutive_enabled),
            "consecutive_loss_scope": "DAILY",
        })
        updated["strategy"]["entry_setups"] = {
            "EMA_PULLBACK": bool(ema_enabled),
            "VWAP_RECLAIM": bool(vwap_enabled),
            "BREAKOUT_RETEST": bool(breakout_enabled),
            "FAILED_RETEST_CONTINUATION": bool(failed_retest_enabled),
            "OPENING_RANGE_RETEST": bool(opening_range_enabled),
            "SQUEEZE_RELEASE": bool(squeeze_enabled),
            "LEVEL_REJECTION": bool(level_enabled),
        }
        _save_and_reload(project_root, database, updated, "Quick settings saved.")

    with st.expander("What the recommended defaults do", expanded=False):
        st.markdown(
            """**Entries:** Market Structure Brain and Chart Trend Follow determine direction and context, but they cannot open a trade alone. A tactical pattern must trigger, and anti-chase protection blocks overextended high-RSI entries.

**Defense:** brief data interruptions preserve the existing stop. Persistent degradation must survive a grace period and consecutive bad observations before the stop can tighten once.

**Trade count:** 25 managed trades is a ceiling, not a quota. Shadow research remains unlimited. The consecutive-loss shutdown counts only the current Eastern trading day and can be disabled."""
        )

    reset_col, note_col = st.columns([1, 3])
    reset_confirm = reset_col.checkbox("Confirm quick reset", key="simple_reset_confirm")
    if reset_col.button("Reset recommended settings", disabled=not reset_confirm, width="stretch"):
        defaults = load_factory_bundle(project_root)
        updated = deepcopy(bundle)
        for section in ("risk", "simulation", "strategy"):
            updated[section] = defaults[section]
        _save_and_reload(project_root, database, updated, "Recommended risk, entry and defense settings restored.")
    note_col.caption("Reset changes only strategy/risk configuration. It does not delete trades, tokens, profiles or the journal.")


def _render_regime_defense_form(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    strategy = bundle["strategy"]
    simulation = bundle["simulation"]
    flags = strategy.get("entry_setups", {})
    with st.form("regime_defense_form"):
        st.markdown("#### Market Structure Brain and optional confirmations")
        t1, t2, t3 = st.columns(3)
        trend_follow = t1.checkbox("Enable secondary Chart Trend Follow", bool(simulation.get("trend_follow_entry_enabled", True)), help="Secondary confirmation. The Market Structure Brain is always the primary trend/pullback/continuation interpreter.")
        trend_min = t2.number_input("Aligned execution timeframes", 2, 3, int(simulation.get("trend_follow_min_aligned_timeframes", 2)), 1)
        library = t3.checkbox("Enable optional pattern library", bool(simulation.get("entry_library_enabled", True)))
        a1, a2, a3, a4 = st.columns(4)
        ema = a1.checkbox("EMA Pullback", bool(flags.get("EMA_PULLBACK", True)))
        vwap = a2.checkbox("VWAP Reclaim / Rejection", bool(flags.get("VWAP_RECLAIM", True)))
        breakout = a3.checkbox("Breakout & Retest", bool(flags.get("BREAKOUT_RETEST", True)))
        failed_retest = a4.checkbox("Failed Retest", bool(flags.get("FAILED_RETEST_CONTINUATION", True)))
        a5, a6, a7 = st.columns(3)
        opening_range = a5.checkbox("Opening Range Retest", bool(flags.get("OPENING_RANGE_RETEST", True)))
        squeeze_release = a6.checkbox("Squeeze Release", bool(flags.get("SQUEEZE_RELEASE", True)))
        level_rejection = a7.checkbox("HTF Level Rejection", bool(flags.get("LEVEL_REJECTION", True)))
        st.caption("The 15m/5m Market Structure Brain owns the durable direction. The 2m/1m charts detect pullback and resumption. Chart Trend Follow and pattern labels are supplementary.")
        brain1, brain2, brain3 = st.columns(3)
        brain_floor = brain1.number_input("Brain entry context floor", 0.0, 100.0, float(strategy.get("market_brain_minimum_entry_score", 55.0)), 1.0, help="Minimum weighted context score after the structure brain confirms impulse or continuation. The old main entry threshold remains available under Entry & scoring.")
        reversal_confirmations = brain2.number_input("Reversal confirmations", 1, 5, int(strategy.get("market_brain_reversal_confirmations", 2)), 1, help="Consecutive evaluations with completed 5m structure failure plus higher-timeframe confirmation before the durable trend flips.")
        structure_buffer = brain3.number_input("Structure buffer (5m ATR)", 0.0, 1.0, float(strategy.get("market_brain_structure_buffer_atr", 0.10)), 0.05)
        brain4, brain5, brain6 = st.columns(3)
        structure_age = brain4.number_input("5m structure max age (min)", 5.0, 240.0, float(strategy.get("market_brain_structure_max_age_minutes", 30.0)), 5.0, help="Older confirmed pivots remain chart context but stop acting as authoritative entry/invalidation anchors.")
        range_entry_floor = brain5.number_input("RANGE directional entry floor", 0.0, 100.0, float(strategy.get("range_directional_entry_floor", 90.0)), 1.0, help="Directional 0DTE entries inside a neutral RANGE regime must clear this stricter raw alignment score.")
        range_confidence_cap = brain6.number_input("RANGE confidence cap", 0.0, 100.0, float(strategy.get("range_directional_confidence_cap", 79.0)), 1.0, help="Prevents a neutral RANGE regime from being presented as STRONG directional conviction.")
        b1, b2, b3, b4 = st.columns(4)
        call2 = b1.number_input("Call 2m RSI max", 1.0, 99.0, float(strategy.get("ema_pullback_call_2m_rsi_max", 38)), 1.0)
        call5 = b2.number_input("Call 5m RSI max", 1.0, 99.0, float(strategy.get("ema_pullback_call_5m_rsi_max", 45)), 1.0)
        put2 = b3.number_input("Put 2m RSI min", 1.0, 99.0, float(strategy.get("ema_pullback_put_2m_rsi_min", 62)), 1.0)
        put5 = b4.number_input("Put 5m RSI min", 1.0, 99.0, float(strategy.get("ema_pullback_put_5m_rsi_min", 55)), 1.0)
        c1, c2, c3 = st.columns(3)
        vwap_distance = c1.number_input("VWAP arm distance (%)", 0.01, 5.0, float(strategy.get("vwap_reclaim_arm_distance_percent", 0.20)), 0.01)
        breakout_buffer = c2.number_input("Breakout buffer (1m ATR)", 0.0, 3.0, float(strategy.get("breakout_buffer_atr", 0.05)), 0.05)
        retest_tolerance = c3.number_input("Retest tolerance (1m ATR)", 0.0, 5.0, float(strategy.get("breakout_retest_tolerance_atr", 0.20)), 0.05)

        st.markdown("#### Regime engine")
        d1, d2, d3, d4 = st.columns(4)
        trend_adx = d1.number_input("Trend ADX minimum", 1.0, 100.0, float(strategy.get("regime_trend_adx", 22)), 1.0)
        opening_rvol = d2.number_input("Opening-drive RVOL", 0.1, 10.0, float(strategy.get("regime_opening_drive_rvol", 1.15)), 0.05)
        opening_minutes = d3.number_input("Opening-drive minutes", 5, 180, int(strategy.get("regime_opening_drive_minutes", 60)), 5)
        range_adx = d4.number_input("Range ADX maximum", 1.0, 100.0, float(strategy.get("regime_range_max_adx", 18)), 1.0)
        e1, e2, e3, e4 = st.columns(4)
        range_sep = e1.number_input("Range EMA separation (%)", 0.01, 5.0, float(strategy.get("regime_range_ema_separation_percent", 0.12)), 0.01)
        exhaustion = e2.number_input("Exhaustion VWAP extension (%)", 0.1, 10.0, float(strategy.get("regime_exhaustion_extension_percent", 1.0)), 0.1)
        squeeze_rvol = e3.number_input("Squeeze/cascade RVOL", 0.1, 10.0, float(strategy.get("regime_squeeze_rvol", 1.35)), 0.05)
        compression = e4.number_input("Compression ATR expansion", 0.1, 2.0, float(strategy.get("regime_compression_atr_expansion", 0.78)), 0.05)

        st.markdown("#### Defense engine")
        f1, f2 = st.columns(2)
        defense_enabled = f1.checkbox("Enable defense engine", bool(simulation.get("defense_engine_enabled", True)))
        defense_exit = f2.checkbox("Allow automatic defense exit", bool(simulation.get("defense_exit_enabled", True)))
        g1, g2, g3, g4 = st.columns(4)
        caution = g1.number_input("Caution threshold", 0.0, 100.0, float(simulation.get("defense_caution_score", 25)), 1.0)
        defensive = g2.number_input("Tighten threshold", 0.0, 100.0, float(simulation.get("defense_defensive_score", 45)), 1.0)
        protect = g3.number_input("Protect threshold", 0.0, 100.0, float(simulation.get("defense_protect_score", 65)), 1.0)
        exit_score = g4.number_input("Exit threshold", 0.0, 100.0, float(simulation.get("defense_exit_score", 82)), 1.0)
        h1, h2, h3, h4, h5 = st.columns(5)
        caution_lock = h1.number_input("Caution min lock R", 0.0, 20.0, float(simulation.get("defense_caution_min_lock_r", 0.0)), 0.1)
        defensive_lock = h2.number_input("Tighten min lock R", 0.0, 20.0, float(simulation.get("defense_defensive_min_lock_r", 0.5)), 0.1)
        protect_lock = h3.number_input("Protect min lock R", 0.0, 20.0, float(simulation.get("defense_protect_min_lock_r", 1.0)), 0.1)
        defensive_fraction = h4.number_input("Tighten peak lock fraction", 0.0, 1.0, float(simulation.get("defense_defensive_peak_lock_fraction", 0.35)), 0.05)
        protect_fraction = h5.number_input("Protect peak lock fraction", 0.0, 1.0, float(simulation.get("defense_protect_peak_lock_fraction", 0.60)), 0.05)
        bid_buffer = st.number_input("Defense stop buffer below current bid (R)", 0.0, 5.0, float(simulation.get("defense_current_bid_buffer_r", 0.10)), 0.05, help="Prevents a newly tightened stop from being placed above the currently executable option bid.")
        submitted = st.form_submit_button("Save regime, setups and defense", type="primary", width="stretch")
    if submitted:
        updated = deepcopy(bundle)
        updated["strategy"].update({
            "entry_setups": {
                "EMA_PULLBACK": bool(ema), "VWAP_RECLAIM": bool(vwap), "BREAKOUT_RETEST": bool(breakout),
                "FAILED_RETEST_CONTINUATION": bool(failed_retest), "OPENING_RANGE_RETEST": bool(opening_range),
                "SQUEEZE_RELEASE": bool(squeeze_release), "LEVEL_REJECTION": bool(level_rejection),
            },
            "ema_pullback_call_2m_rsi_max": float(call2), "ema_pullback_call_5m_rsi_max": float(call5),
            "ema_pullback_put_2m_rsi_min": float(put2), "ema_pullback_put_5m_rsi_min": float(put5),
            "vwap_reclaim_arm_distance_percent": float(vwap_distance), "breakout_buffer_atr": float(breakout_buffer),
            "breakout_retest_tolerance_atr": float(retest_tolerance), "regime_trend_adx": float(trend_adx),
            "regime_opening_drive_rvol": float(opening_rvol), "regime_opening_drive_minutes": int(opening_minutes),
            "regime_range_max_adx": float(range_adx), "regime_range_ema_separation_percent": float(range_sep),
            "regime_exhaustion_extension_percent": float(exhaustion), "regime_squeeze_rvol": float(squeeze_rvol),
            "regime_compression_atr_expansion": float(compression),
            "market_brain_minimum_entry_score": float(brain_floor),
            "market_brain_reversal_confirmations": int(reversal_confirmations),
            "market_brain_structure_buffer_atr": float(structure_buffer),
            "market_brain_structure_max_age_minutes": float(structure_age),
            "range_directional_entry_floor": float(range_entry_floor),
            "range_directional_confidence_cap": float(range_confidence_cap),
        })
        updated["simulation"].update({
            "trend_follow_entry_enabled": bool(trend_follow),
            "trend_follow_min_aligned_timeframes": int(trend_min),
            "entry_library_enabled": bool(library), "defense_engine_enabled": bool(defense_enabled),
            "defense_exit_enabled": bool(defense_exit), "defense_caution_score": float(caution),
            "defense_defensive_score": float(defensive), "defense_protect_score": float(protect),
            "defense_exit_score": float(exit_score), "defense_caution_min_lock_r": float(caution_lock),
            "defense_defensive_min_lock_r": float(defensive_lock), "defense_protect_min_lock_r": float(protect_lock),
            "defense_defensive_peak_lock_fraction": float(defensive_fraction),
            "defense_protect_peak_lock_fraction": float(protect_fraction),
            "defense_current_bid_buffer_r": float(bid_buffer),
        })
        _save_and_reload(project_root, database, updated, "Regime, setup and defense settings saved.")

def _render_profiles(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]], active_profile: str) -> None:
    profiles = list_profiles(project_root)
    names = [profile.name for profile in profiles]
    st.markdown("#### Saved profiles")
    st.caption("Profiles store the complete six-file configuration, including the profit-lock ladder and GEX settings.")

    if names:
        selected = st.selectbox("Profile", names, index=names.index(active_profile) if active_profile in names else 0)
        selected_doc = load_profile(project_root, selected)
        st.caption(selected_doc.get("description") or "No description")
        b1, b2, b3, b4 = st.columns(4)
        if b1.button("Load profile", type="primary", width="stretch"):
            apply_profile(project_root, selected)
            database.set_state("active_config_profile", selected)
            st.success(f"Loaded profile: {selected}")
            st.rerun()
        if b2.button("Update from current", width="stretch"):
            save_profile(project_root, selected, str(selected_doc.get("description", "")), bundle)
            database.set_state("active_config_profile", selected)
            st.success(f"Updated profile: {selected}")
            st.rerun()
        b3.download_button(
            "Export profile",
            export_profile_bytes(project_root, selected),
            file_name=f"{_slug(selected)}.lmc-profile.json",
            mime="application/json",
            width="stretch",
        )
        confirm_delete = b4.checkbox("Confirm delete", key=f"delete_profile_confirm_{selected}")
        if b4.button("Delete", disabled=not confirm_delete, width="stretch"):
            delete_profile(project_root, selected)
            if active_profile == selected:
                database.set_state("active_config_profile", "Custom")
            st.success(f"Deleted profile: {selected}")
            st.rerun()
    else:
        st.info("No saved profiles yet. Create one below.")

    st.divider()
    left, right = st.columns(2)
    with left:
        with st.form("create_profile_form"):
            st.markdown("#### Save current setup as a profile")
            new_name = st.text_input("Profile name", placeholder="Example: Trend Day")
            description = st.text_area("Description", placeholder="When and why this setup should be used", height=90)
            create = st.form_submit_button("Create profile", type="primary", width="stretch")
        if create:
            try:
                save_profile(project_root, new_name, description, bundle)
                database.set_state("active_config_profile", new_name.strip())
                st.success(f"Profile created: {new_name.strip()}")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

        current_export = (json.dumps(profile_document("Current Configuration", "Exported active configuration", bundle), indent=2) + "\n").encode("utf-8")
        st.download_button(
            "Export current configuration",
            current_export,
            file_name="lmc-current-configuration.json",
            mime="application/json",
            width="stretch",
        )

    with right:
        st.markdown("#### Import a profile")
        uploaded = st.file_uploader("Profile JSON", type=["json"], key="profile_import")
        override_name = st.text_input("Optional imported profile name")
        if st.button("Import profile", disabled=uploaded is None, width="stretch"):
            try:
                path = import_profile_bytes(project_root, uploaded.getvalue(), override_name or None)
                st.success(f"Imported profile: {path.stem}")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    st.divider()
    st.markdown("#### Factory defaults")
    f1, f2 = st.columns([1, 3])
    confirm_factory = f1.checkbox("Confirm reset", key="factory_reset_confirm")
    if f1.button("Restore factory defaults", disabled=not confirm_factory, width="stretch"):
        defaults = load_factory_bundle(project_root)
        save_bundle(project_root, defaults)
        database.set_state("active_config_profile", "Factory Default")
        st.success("Factory defaults restored.")
        st.rerun()
    f2.caption("Restores the v1.1 recommended strategy. It does not delete the Schwab token, journal, trades, or saved profiles.")


def _render_trading_form(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    risk = bundle["risk"]
    simulation = bundle["simulation"]
    with st.form("trading_risk_form"):
        st.markdown("#### Position sizing and limits")
        a1, a2, a3, a4 = st.columns(4)
        contracts = a1.number_input("Contracts per trade", 1, 20, int(simulation.get("contracts_per_trade", 2)), 1)
        max_contracts = a2.number_input("Hard max contracts", 1, 50, int(risk.get("max_contracts_per_trade", 2)), 1)
        max_open = a3.number_input("Maximum open positions", 1, 10, int(risk.get("max_open_positions", 1)), 1)
        max_risk = a4.number_input("Maximum risk per trade ($)", 1.0, 10000.0, float(risk.get("max_risk_per_trade_dollars", 200)), 10.0)

        b1, b2, b3, b4 = st.columns(4)
        daily_loss = b1.number_input("Maximum daily loss ($)", 1.0, 50000.0, float(risk.get("max_daily_loss_dollars", 300)), 25.0)
        weekly_loss = b2.number_input("Maximum weekly loss ($)", 1.0, 250000.0, float(risk.get("max_weekly_loss_dollars", 800)), 50.0)
        consecutive = b3.number_input("Daily consecutive-loss stop", 1, 20, int(risk.get("max_consecutive_losses", 3)), 1)
        cooldown = b4.number_input("Minutes between trades", 0, 240, int(simulation.get("minimum_minutes_between_trades", 5)), 1)
        consecutive_enabled = st.checkbox(
            "Enable consecutive-loss shutdown (resets each Eastern trading day)",
            bool(risk.get("consecutive_loss_shutdown_enabled", True)),
        )

        st.markdown("#### Green Day Protection")
        st.caption("After a monster winner/strong realized day, protect the high-water mark. Losing attempts are non-consecutive: a small win does not reset them unless daily P&L makes a new peak.")
        g1, g2, g3, g4 = st.columns(4)
        green_enabled = g1.checkbox("Enable Green Day Protection", bool(risk.get("green_day_protection_enabled", True)))
        green_activation = g2.number_input("Activate at daily P&L ($)", 1.0, 50000.0, float(risk.get("green_day_activation_pnl_dollars", 300.0)), 25.0)
        green_trade_r = g3.number_input("Or single winner reaches R", 0.5, 20.0, float(risk.get("green_day_activation_single_trade_r", 3.0)), 0.5)
        green_failures = g4.number_input("Losses since P&L peak → stop", 1, 20, int(risk.get("green_day_max_losses_since_peak", 3)), 1)
        g5, g6 = st.columns(2)
        green_min_peak = g5.number_input("Minimum peak for giveback rule ($)", 1.0, 50000.0, float(risk.get("green_day_min_peak_pnl_for_giveback", 300.0)), 25.0)
        green_giveback_pct = g6.number_input("Maximum giveback from peak (%)", 1.0, 95.0, 100.0 * float(risk.get("green_day_max_peak_giveback_fraction", 0.30)), 5.0)

        st.markdown("#### Managed and shadow testing policy")
        c1, c2, c3, c4 = st.columns(4)
        managed_limit = c1.number_input("Managed daily limit", 1, 100, int(simulation.get("managed_daily_trade_limit", 25)), 1)
        shadow_enabled = c2.checkbox("Unlimited shadow research", bool(simulation.get("shadow_execution_enabled", True)))
        reset_required = c3.checkbox(
            "Require same-direction reset",
            bool(simulation.get("same_direction_reentry_requires_reset", simulation.get("same_setup_reentry_requires_reset", True))),
            help="After a CALL/PUT exit, changing tactical setup names does not bypass the guard. Direction must clear or the tactical trigger must disappear before a fresh same-direction entry.",
        )
        fee = c4.number_input("Fee per contract ($)", 0.0, 20.0, float(simulation.get("per_contract_fee_dollars", 0.65)), 0.05)
        d1, d2 = st.columns(2)
        paper_default = d1.checkbox("Paper automation starts ON", bool(simulation.get("paper_automation_enabled", True)))
        d2.caption("Shadow trades never call Schwab order endpoints and do not consume the managed daily allowance.")

        st.markdown("#### Trading window and hard safety")
        e1, e2, e3, e4 = st.columns(4)
        entry_start = e1.text_input("Entry start ET", str(risk.get("entry_start_et", "09:45")))
        entry_cutoff = e2.text_input("Entry cutoff ET", str(risk.get("entry_cutoff_et", "15:15")))
        quote_age = e3.number_input("Underlying quote age limit (sec)", 1, 300, int(risk.get("max_quote_age_seconds", 15)), 1)
        future_tolerance = e4.number_input("Future timestamp tolerance (sec)", 0, 60, int(risk.get("max_future_quote_seconds", 5)), 1)
        f1, f2, f3, f4 = st.columns(4)
        allow_averaging = f1.checkbox("Allow averaging down", bool(risk.get("allow_averaging_down", False)))
        allow_overnight = f2.checkbox("Allow overnight", bool(risk.get("allow_overnight", False)))
        allow_market = f3.checkbox("Allow market orders", bool(risk.get("allow_market_orders", False)))
        enforce_rr = f4.checkbox("Enforce minimum reward/risk", bool(risk.get("enforce_min_reward_to_risk", False)))
        min_rr = st.number_input("Minimum reward/risk", 0.0, 20.0, float(risk.get("min_reward_to_risk", 0.0)), 0.1)

        submitted = st.form_submit_button("Save trading and risk settings", type="primary", width="stretch")
    if submitted:
        updated = deepcopy(bundle)
        updated["risk"].update({
            "max_contracts_per_trade": int(max_contracts),
            "max_open_positions": int(max_open),
            "max_trades_per_day": int(managed_limit),
            "max_consecutive_losses": int(consecutive),
            "consecutive_loss_shutdown_enabled": bool(consecutive_enabled),
            "consecutive_loss_scope": "DAILY",
            "max_daily_loss_dollars": float(daily_loss),
            "max_weekly_loss_dollars": float(weekly_loss),
            "max_quote_age_seconds": int(quote_age),
            "min_reward_to_risk": float(min_rr),
            "entry_start_et": entry_start.strip(),
            "entry_cutoff_et": entry_cutoff.strip(),
            "allow_averaging_down": bool(allow_averaging),
            "allow_overnight": bool(allow_overnight),
            "allow_market_orders": bool(allow_market),
            "max_risk_per_trade_dollars": float(max_risk),
            "enforce_min_reward_to_risk": bool(enforce_rr),
            "max_future_quote_seconds": int(future_tolerance),
            "green_day_protection_enabled": bool(green_enabled),
            "green_day_activation_pnl_dollars": float(green_activation),
            "green_day_activation_single_trade_r": float(green_trade_r),
            "green_day_max_losses_since_peak": int(green_failures),
            "green_day_min_peak_pnl_for_giveback": float(green_min_peak),
            "green_day_max_peak_giveback_fraction": float(green_giveback_pct) / 100.0,
        })
        updated["simulation"].update({
            "contracts_per_trade": int(contracts),
            "managed_daily_trade_limit": int(managed_limit),
            "normal_daily_trade_limit": int(managed_limit),
            "extended_daily_trade_limit": int(managed_limit),
            "minimum_minutes_between_trades": int(cooldown),
            "per_contract_fee_dollars": float(fee),
            "extended_trading_requires_positive_daily_pnl": False,
            "extended_trading_requires_strong_setup": False,
            "shadow_execution_enabled": bool(shadow_enabled),
            "same_setup_reentry_requires_reset": bool(reset_required),
            "same_direction_reentry_requires_reset": bool(reset_required),
            "paper_automation_enabled": bool(paper_default),
        })
        _save_and_reload(project_root, database, updated, "Trading and risk settings saved.")


def _render_entry_form(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    strategy = bundle["strategy"]
    simulation = bundle["simulation"]
    with st.form("entry_scoring_form"):
        st.markdown("#### Setup score")
        a1, a2, a3, a4 = st.columns(4)
        watch_score = a1.number_input("Watch score", 0.0, 100.0, float(strategy.get("watch_score", 55)), 1.0)
        entry_score = a2.number_input("Minimum entry score", 0.0, 100.0, float(strategy.get("minimum_entry_score", 72)), 1.0)
        strong_score = a3.number_input("Strong setup score", 0.0, 100.0, float(strategy.get("strong_entry_score", 85)), 1.0)
        aligned = a4.number_input("Minimum aligned markets", 1, 4, int(strategy.get("minimum_aligned_markets", 3)), 1)

        st.markdown("#### Entry trigger")
        b1, b2, b3, b4 = st.columns(4)
        trigger_enabled = b1.checkbox("Require pullback/breakout trigger", bool(simulation.get("entry_trigger_enabled", True)))
        trigger_mode = b2.selectbox(
            "Trigger mode",
            ["PULLBACK_OR_BREAKOUT", "PULLBACK_ONLY", "BREAKOUT_ONLY", "IMMEDIATE_AFTER_SCORE"],
            index=_choice_index(["PULLBACK_OR_BREAKOUT", "PULLBACK_ONLY", "BREAKOUT_ONLY", "IMMEDIATE_AFTER_SCORE"], str(strategy.get("entry_trigger_mode", "PULLBACK_OR_BREAKOUT"))),
        )
        ema_tolerance = b3.number_input("EMA pullback tolerance (%)", 0.0, 5.0, float(simulation.get("pullback_ema_tolerance_percent", 0.15)), 0.01)
        breakout_lookback = b4.number_input("Breakout lookback snapshots", 2, 100, int(simulation.get("breakout_lookback_snapshots", 5)), 1)
        c1, c2 = st.columns(2)
        breakout_adx = c1.number_input("Breakout minimum ADX", 0.0, 100.0, float(simulation.get("breakout_requires_adx", 25.0)), 1.0)
        breakout_rvol = c2.number_input("Breakout minimum relative volume", 0.0, 20.0, float(simulation.get("breakout_requires_rvol", 0.9)), 0.05)
        c3, c4 = st.columns(2)
        require_tactical = c3.checkbox("Require tactical setup trigger", bool(simulation.get("require_tactical_entry_trigger", True)), help="Market Structure Brain and Chart Trend Follow remain context; a pullback, reclaim, retest, squeeze, or level-rejection pattern must actually trigger.")
        anti_chase = c4.checkbox("Enable adaptive anti-chase protection", bool(simulation.get("anti_chase_enabled", True)))
        st.caption("v1.8.12.2 hierarchy: 5m structure/regime → 2m primary execution → 1m timing confirmation, with a separate confirmed capitulation-reversal authority. A hot 1m print alone cannot veto a qualified trend/retest.")
        ac1, ac2, ac3 = st.columns(3)
        anti_chase_rsi = ac1.number_input("Standard 2m RSI exhaustion", 50.0, 95.0, float(simulation.get("anti_chase_rsi_threshold", 72.0)), 1.0)
        anti_chase_1m = ac2.number_input("Standard 1m confirmation RSI", 50.0, 95.0, float(simulation.get("anti_chase_1m_confirmation_rsi_threshold", 70.0)), 1.0)
        anti_chase_extension = ac3.number_input("Standard extension (ATR vs 2m EMA9)", 0.0, 5.0, float(simulation.get("anti_chase_min_pullback_atr", 0.20)), 0.05)
        ac4, ac5, ac6 = st.columns(3)
        trend_2m_rsi = ac4.number_input("Trend/retest 2m RSI exhaustion", 50.0, 99.0, float(simulation.get("anti_chase_trend_reset_2m_rsi_threshold", 80.0)), 1.0)
        trend_1m_rsi = ac5.number_input("Trend/retest 1m confirmation RSI", 50.0, 99.0, float(simulation.get("anti_chase_trend_reset_1m_rsi_threshold", 75.0)), 1.0)
        trend_extension = ac6.number_input("Trend/retest extension (ATR vs 2m EMA9)", 0.1, 5.0, float(simulation.get("anti_chase_trend_reset_extension_atr", 1.0)), 0.05)
        ac7, ac8 = st.columns(2)
        htf_5m_rsi = ac7.number_input(
            "Continuation 5m extreme RSI", 5.0, 49.0,
            float(simulation.get("anti_chase_5m_extreme_rsi_threshold", 25.0)), 1.0,
            help="Lower threshold for PUT exhaustion; CALL uses the symmetric upper threshold (100 - value).",
        )
        htf_15m_rsi = ac8.number_input(
            "Continuation 15m extreme RSI", 5.0, 49.0,
            float(simulation.get("anti_chase_15m_extreme_rsi_threshold", 20.0)), 1.0,
            help="Both 5m and 15m must be extreme before the continuation-specific exhaustion veto fires.",
        )

        st.markdown("#### Quality-first direction authority")
        st.caption("1m cannot overrule durable context by itself. Monthly/weekly/daily/4h opposition stops being an absolute veto only when session context and 5m/2m execution context strongly agree; 1m is used for timing/confirmation.")
        qa1, qa2, qa3, qa4, qa5 = st.columns(5)
        session_floor = qa1.number_input("Session alignment floor", -100.0, 100.0, float(strategy.get("session_context_entry_floor", 5.0)), 5.0)
        higher_floor = qa2.number_input("HTF countertrend floor", -100.0, 100.0, float(strategy.get("higher_timeframe_countertrend_floor", -45.0)), 5.0)
        session_override = qa3.number_input("Override session floor", -100.0, 100.0, float(strategy.get("higher_timeframe_override_session_score", 25.0)), 5.0)
        execution_override = qa4.number_input("Override execution floor", -100.0, 100.0, float(strategy.get("higher_timeframe_override_execution_score", 25.0)), 5.0)
        day_extreme_buffer = qa5.number_input("Day-extreme chase buffer (ATR)", 0.0, 3.0, float(simulation.get("anti_chase_day_extreme_buffer_atr", 0.25)), 0.05)

        st.markdown("#### Extreme bullish reversal (capitulation CALL)")
        st.caption("Bullish-only by design. An extreme 15m RSI/Bollinger move plus volume and 1h lower-band capitulation only ARMS the setup; 1m/2m recovery is required before countertrend CALL authority is granted. No symmetric overbought→PUT rule is enabled.")
        er1, er2, er3, er4 = st.columns(4)
        extreme_enabled = er1.checkbox("Enable extreme bullish reversal", bool(strategy.get("extreme_bullish_reversal_enabled", True)))
        extreme_rsi = er2.number_input("15m RSI maximum", 5.0, 45.0, float(strategy.get("extreme_reversal_15m_rsi_max", 30.0)), 1.0)
        extreme_close_z = er3.number_input("15m close σ threshold", -6.0, -1.0, float(strategy.get("extreme_reversal_15m_close_z_max", -3.0)), 0.1)
        extreme_wick_z = er4.number_input("15m wick σ threshold", -8.0, -1.0, float(strategy.get("extreme_reversal_15m_wick_z_max", -3.5)), 0.1)
        er5, er6, er7, er8 = st.columns(4)
        extreme_rvol = er5.number_input("15m minimum RVOL", 0.5, 10.0, float(strategy.get("extreme_reversal_15m_rvol_min", 1.5)), 0.1)
        extreme_1h_rsi = er6.number_input("1h RSI support maximum", 5.0, 60.0, float(strategy.get("extreme_reversal_1h_rsi_max", 40.0)), 1.0)
        extreme_rebound = er7.number_input("Minimum rebound from low (ATR)", 0.1, 3.0, float(strategy.get("extreme_reversal_min_rebound_atr", 0.50)), 0.05)
        extreme_authority = er8.number_input("Reversal authority score", 50.0, 100.0, float(strategy.get("extreme_reversal_authority_score", 85.0)), 1.0)

        st.markdown("#### VWAP extension scoring")
        d1, d2, d3 = st.columns(3)
        normal_full = d1.number_input("Normal full-score extension (%)", 0.0, 10.0, float(strategy.get("normal_extension_full_score_percent", 0.35)), 0.05)
        normal_partial = d2.number_input("Normal partial-score extension (%)", 0.0, 10.0, float(strategy.get("normal_extension_partial_score_percent", 0.75)), 0.05)
        normal_max = d3.number_input("Normal maximum extension (%)", 0.0, 20.0, float(strategy.get("normal_extension_max_score_percent", 1.0)), 0.05)
        e1, e2, e3 = st.columns(3)
        trend_full = e1.number_input("Trend-day full-score extension (%)", 0.0, 20.0, float(strategy.get("trend_day_extension_full_score_percent", 0.75)), 0.05)
        trend_partial = e2.number_input("Trend-day partial-score extension (%)", 0.0, 20.0, float(strategy.get("trend_day_extension_partial_score_percent", 1.0)), 0.05)
        trend_max = e3.number_input("Trend-day maximum extension (%)", 0.0, 30.0, float(strategy.get("trend_day_extension_max_score_percent", 1.5)), 0.05)

        st.markdown("#### VIX, breadth and market confirmation")
        f1, f2, f3, f4 = st.columns(4)
        max_vix_calls = f1.number_input("Max VIX change for calls (%)", -20.0, 50.0, float(strategy.get("maximum_vix_change_for_calls", 1.0)), 0.1)
        min_vix_puts = f2.number_input("Min VIX change for puts (%)", -20.0, 50.0, float(strategy.get("minimum_vix_change_for_puts", 0.5)), 0.1)
        min_breadth_calls = f3.number_input("Minimum breadth for calls (%)", 0.0, 100.0, float(strategy.get("minimum_breadth_for_calls", 60.0)), 1.0)
        max_breadth_puts = f4.number_input("Maximum breadth for puts (%)", 0.0, 100.0, float(strategy.get("maximum_breadth_for_puts", 40.0)), 1.0)
        require_spx = st.checkbox("Require SPX/SPY confirmation", bool(strategy.get("require_spx_confirmation", True)))

        submitted = st.form_submit_button("Save entry and scoring settings", type="primary", width="stretch")
    if submitted:
        updated = deepcopy(bundle)
        updated["strategy"].update({
            "watch_score": float(watch_score),
            "minimum_entry_score": float(entry_score),
            "strong_entry_score": float(strong_score),
            "minimum_aligned_markets": int(aligned),
            "entry_trigger_mode": trigger_mode,
            "normal_extension_full_score_percent": float(normal_full),
            "normal_extension_partial_score_percent": float(normal_partial),
            "normal_extension_max_score_percent": float(normal_max),
            "trend_day_extension_full_score_percent": float(trend_full),
            "trend_day_extension_partial_score_percent": float(trend_partial),
            "trend_day_extension_max_score_percent": float(trend_max),
            "maximum_vix_change_for_calls": float(max_vix_calls),
            "minimum_vix_change_for_puts": float(min_vix_puts),
            "minimum_breadth_for_calls": float(min_breadth_calls),
            "maximum_breadth_for_puts": float(max_breadth_puts),
            "require_spx_confirmation": bool(require_spx),
            "session_context_entry_floor": float(session_floor),
            "higher_timeframe_countertrend_floor": float(higher_floor),
            "higher_timeframe_override_session_score": float(session_override),
            "higher_timeframe_override_execution_score": float(execution_override),
            "extreme_bullish_reversal_enabled": bool(extreme_enabled),
            "extreme_reversal_15m_rsi_max": float(extreme_rsi),
            "extreme_reversal_15m_close_z_max": float(extreme_close_z),
            "extreme_reversal_15m_wick_z_max": float(extreme_wick_z),
            "extreme_reversal_15m_rvol_min": float(extreme_rvol),
            "extreme_reversal_1h_rsi_max": float(extreme_1h_rsi),
            "extreme_reversal_min_rebound_atr": float(extreme_rebound),
            "extreme_reversal_authority_score": float(extreme_authority),
        })
        updated["simulation"].update({
            "entry_trigger_enabled": bool(trigger_enabled),
            "pullback_ema_tolerance_percent": float(ema_tolerance),
            "breakout_lookback_snapshots": int(breakout_lookback),
            "breakout_requires_adx": float(breakout_adx),
            "breakout_requires_rvol": float(breakout_rvol),
            "require_tactical_entry_trigger": bool(require_tactical),
            "anti_chase_enabled": bool(anti_chase),
            "anti_chase_rsi_threshold": float(anti_chase_rsi),
            "anti_chase_1m_confirmation_rsi_threshold": float(anti_chase_1m),
            "anti_chase_min_pullback_atr": float(anti_chase_extension),
            "anti_chase_trend_reset_2m_rsi_threshold": float(trend_2m_rsi),
            "anti_chase_trend_reset_1m_rsi_threshold": float(trend_1m_rsi),
            "anti_chase_trend_reset_extension_atr": float(trend_extension),
            "anti_chase_5m_extreme_rsi_threshold": float(htf_5m_rsi),
            "anti_chase_15m_extreme_rsi_threshold": float(htf_15m_rsi),
            "anti_chase_day_extreme_buffer_atr": float(day_extreme_buffer),
        })
        _save_and_reload(project_root, database, updated, "Entry and scoring settings saved.")


def _render_options_form(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    options = bundle["options"]
    weights = dict(options.get("score_weights", {}))
    with st.form("options_form"):
        st.markdown("#### Contract selection")
        a1, a2, a3, a4 = st.columns(4)
        strike_count = a1.number_input("Option-chain strike count", 5, 200, int(options.get("strike_count", 40)), 5)
        allowed_dtes_text = a2.text_input("Allowed DTEs", ",".join(str(value) for value in options.get("allowed_dtes", [0])))
        preferred_dte = a3.number_input("Preferred DTE", 0, 365, int(options.get("preferred_dte", 0)), 1)
        target_delta = a4.number_input("Target absolute delta", 0.01, 0.99, float(options.get("target_delta", 0.5)), 0.01)
        b1, b2, b3, b4 = st.columns(4)
        min_delta = b1.number_input("Minimum absolute delta", 0.01, 0.99, float(options.get("min_abs_delta", 0.4)), 0.01)
        max_delta = b2.number_input("Maximum absolute delta", 0.01, 0.99, float(options.get("max_abs_delta", 0.62)), 0.01)
        min_volume = b3.number_input("Minimum option volume", 0, 10000000, int(options.get("min_volume", 100)), 50)
        target_volume = b4.number_input("Target option volume", 0, 10000000, int(options.get("target_volume", 3000)), 100)
        c1, c2, c3, c4 = st.columns(4)
        max_spread_dollars = c1.number_input("Maximum spread ($)", 0.01, 20.0, float(options.get("max_spread_dollars", 0.2)), 0.01)
        max_spread_percent = c2.number_input("Maximum spread (%)", 0.1, 100.0, float(options.get("max_spread_percent", 8.0)), 0.5)
        max_premium = c3.number_input("Maximum premium ($)", 0.05, 500.0, float(options.get("max_premium_dollars", 10.0)), 0.25)
        quote_age = c4.number_input("Maximum quote age (sec)", 1, 600, int(options.get("max_option_quote_age_seconds", 45)), 5)
        d1, d2 = st.columns(2)
        require_timestamp = d1.checkbox("Require option timestamp", bool(options.get("require_quote_timestamp", True)))
        minimum_score = d2.number_input("Minimum contract validation score", 0.0, 100.0, float(options.get("minimum_candidate_score", 65)), 1.0)

        st.markdown("#### Contract score weights")
        w1, w2, w3, w4 = st.columns(4)
        delta_weight = w1.number_input("Delta weight", 0.0, 10.0, float(weights.get("delta", 0.35)), 0.05)
        spread_weight = w2.number_input("Spread weight", 0.0, 10.0, float(weights.get("spread", 0.3)), 0.05)
        liquidity_weight = w3.number_input("Liquidity weight", 0.0, 10.0, float(weights.get("liquidity", 0.25)), 0.05)
        dte_weight = w4.number_input("DTE weight", 0.0, 10.0, float(weights.get("dte", 0.1)), 0.05)

        profile_name = st.text_input("Profile label", str(options.get("profile_name", "Intraday options")))
        submitted = st.form_submit_button("Save option settings", type="primary", width="stretch")
    if submitted:
        try:
            allowed_dtes = sorted(set(int(value.strip()) for value in allowed_dtes_text.split(",") if value.strip() != ""))
        except ValueError:
            st.error("Allowed DTEs must be comma-separated integers.")
            return
        updated = deepcopy(bundle)
        updated["options"].update({
            "profile_name": profile_name.strip(),
            "strike_count": int(strike_count),
            "allowed_dtes": allowed_dtes,
            "preferred_dte": int(preferred_dte),
            "target_delta": float(target_delta),
            "min_abs_delta": float(min_delta),
            "max_abs_delta": float(max_delta),
            "min_volume": int(min_volume),
            "target_volume": int(target_volume),
            "max_spread_dollars": float(max_spread_dollars),
            "max_spread_percent": float(max_spread_percent),
            "max_premium_dollars": float(max_premium),
            "max_option_quote_age_seconds": int(quote_age),
            "require_quote_timestamp": bool(require_timestamp),
            "minimum_candidate_score": float(minimum_score),
            "score_weights": {
                "delta": float(delta_weight),
                "spread": float(spread_weight),
                "liquidity": float(liquidity_weight),
                "dte": float(dte_weight),
            },
        })
        _save_and_reload(project_root, database, updated, "Option settings saved.")


def _render_exit_form(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    simulation = bundle["simulation"]
    ladder = simulation.get("profit_lock_ladder", [])
    normalized_rows = []
    for row in ladder if isinstance(ladder, list) else []:
        if not isinstance(row, dict):
            continue
        normalized_rows.append({
            "Enabled": bool(row.get("enabled", True)),
            "Trigger R": float(row.get("trigger_r", 1.0)),
            "Action": "Breakeven" if row.get("lock") == "fee_adjusted_breakeven" else "Lock R",
            "Lock R": float(row.get("lock_r", 0.0)),
        })
    if not normalized_rows:
        normalized_rows = [
            {"Enabled": True, "Trigger R": 1.0, "Action": "Breakeven", "Lock R": 0.0},
            {"Enabled": True, "Trigger R": 1.5, "Action": "Lock R", "Lock R": 0.5},
            {"Enabled": True, "Trigger R": 2.0, "Action": "Lock R", "Lock R": 1.0},
            {"Enabled": True, "Trigger R": 3.0, "Action": "Lock R", "Lock R": 2.0},
        ]

    with st.form("exits_form"):
        st.markdown("#### Initial stop and exit logic")
        a1, a2, a3, a4 = st.columns(4)
        premium_stop = a1.number_input("Initial premium stop (%)", 1.0, 99.0, float(simulation.get("premium_stop_percent", 0.25)) * 100, 1.0)
        structure_buffer = a2.number_input("5m structure buffer (ATR)", 0.0, 5.0, float(simulation.get("structure_buffer_atr_multiple", 0.1)), 0.05)
        stagnation_minutes = a3.number_input("Stagnation minutes", 1, 360, int(simulation.get("stagnation_minutes", 30)), 5)
        close_minutes = a4.number_input("Forced exit before close (min)", 1, 180, int(simulation.get("force_exit_minutes_before_close", 15)), 1)
        b1, b2 = st.columns(2)
        stagnation_progress = b1.number_input("Stagnation minimum progress (R)", 0.0, 20.0, float(simulation.get("stagnation_min_progress_r", 0.5)), 0.1)
        stagnation_signals = b2.number_input("Weakening signals required", 1, 10, int(simulation.get("stagnation_min_weakening_signals", 2)), 1)
        c1, c2, c3, c4 = st.columns(4)
        structure_enabled = c1.checkbox("Enable 5m structure exit", bool(simulation.get("structure_exit_enabled", True)))
        stagnation_enabled = c2.checkbox("Enable stagnation exit", bool(simulation.get("stagnation_exit_enabled", True)))
        data_exit_enabled = c3.checkbox("Safety-exit if held-option bid stays missing", bool(simulation.get("data_failure_exit_enabled", True)))
        fixed_target_enabled = c4.checkbox("Enable fixed profit target", bool(simulation.get("fixed_profit_target_enabled", False)))
        d1, d2 = st.columns(2)
        data_exit_seconds = d1.number_input(
            "Missing held-option bid before safety exit (seconds)",
            1.0,
            120.0,
            float(simulation.get("data_degradation_exit_seconds", 12.0)),
            1.0,
        )
        data_stop_buffer_r = d2.number_input(
            "Data-defense stop buffer (R)",
            0.05,
            2.0,
            float(simulation.get("data_defense_stop_buffer_r", 0.25)),
            0.05,
        )
        d3, d4, d5 = st.columns(3)
        data_grace = d3.number_input("Data-defense grace period (seconds)", 0.0, 60.0, float(simulation.get("data_defense_grace_seconds", 8.0)), 1.0)
        bad_observations = d4.number_input("Bad observations required", 1, 20, int(simulation.get("data_defense_bad_observations_required", 3)), 1)
        recovery_observations = d5.number_input("Healthy observations to recover", 1, 20, int(simulation.get("data_defense_recovery_observations_required", 2)), 1)
        st.caption("Transient failures preserve the existing stop. Persistent degradation can tighten it once. A safety exit is armed only when the held-option bid itself remains unavailable; stale QQQ/context data alone does not force an exit while that bid is live.")

        st.markdown("#### Fast-move protection")
        fp1, fp2, fp3, fp4 = st.columns(4)
        fast_profit_enabled = fp1.checkbox("Protect fast early gains", bool(simulation.get("fast_profit_protection_enabled", True)))
        fast_profit_trigger = fp2.number_input("Fast trigger (R)", 0.1, 5.0, float(simulation.get("fast_profit_trigger_r", 0.50)), 0.05)
        fast_profit_window = fp3.number_input("Fast window (seconds)", 5, 600, int(simulation.get("fast_profit_window_seconds", 90)), 5)
        fast_profit_lock = fp4.number_input("Fast lock (R; 0 = fee-adjusted BE)", 0.0, 5.0, float(simulation.get("fast_profit_lock_r", 0.0)), 0.05)

        st.markdown("#### Profit-lock ladder")
        profit_lock_enabled = st.checkbox("Enable premium profit-lock ladder", bool(simulation.get("profit_lock_enabled", True)))
        ladder_frame = pd.DataFrame(normalized_rows)
        edited_ladder = st.data_editor(
            ladder_frame,
            hide_index=True,
            num_rows="dynamic",
            width="stretch",
            column_config={
                "Enabled": st.column_config.CheckboxColumn("Enabled"),
                "Trigger R": st.column_config.NumberColumn("Trigger R", min_value=0.1, max_value=100.0, step=0.1, format="%.2f"),
                "Action": st.column_config.SelectboxColumn("Action", options=["Breakeven", "Lock R"]),
                "Lock R": st.column_config.NumberColumn("Lock R", min_value=-5.0, max_value=100.0, step=0.1, format="%.2f"),
            },
            key="profit_lock_editor",
        )
        st.caption("Add or delete rows directly. The stop ratchets only toward profit and never loosens.")
        submitted = st.form_submit_button("Save exit and profit-lock settings", type="primary", width="stretch")
    if submitted:
        rows: list[dict[str, Any]] = []
        for _, row in edited_ladder.iterrows():
            if pd.isna(row.get("Trigger R")):
                continue
            action = str(row.get("Action", "Lock R"))
            rows.append({
                "enabled": bool(row.get("Enabled", True)),
                "trigger_r": float(row.get("Trigger R")),
                "lock": "fee_adjusted_breakeven" if action == "Breakeven" else "lock_r",
                "lock_r": 0.0 if action == "Breakeven" else float(row.get("Lock R", 0.0)),
            })
        rows = sorted(rows, key=lambda item: item["trigger_r"])
        updated = deepcopy(bundle)
        updated["simulation"].update({
            "premium_stop_percent": float(premium_stop) / 100.0,
            "fixed_profit_target_enabled": bool(fixed_target_enabled),
            "structure_exit_enabled": bool(structure_enabled),
            "structure_buffer_atr_multiple": float(structure_buffer),
            "stagnation_exit_enabled": bool(stagnation_enabled),
            "stagnation_minutes": int(stagnation_minutes),
            "stagnation_min_progress_r": float(stagnation_progress),
            "stagnation_min_weakening_signals": int(stagnation_signals),
            "data_failure_exit_enabled": bool(data_exit_enabled),
            "data_degradation_exit_seconds": float(data_exit_seconds),
            "data_defense_stop_buffer_r": float(data_stop_buffer_r),
            "data_defense_grace_seconds": float(data_grace),
            "data_defense_bad_observations_required": int(bad_observations),
            "data_defense_recovery_observations_required": int(recovery_observations),
            "data_defense_tighten_once": True,
            "fast_profit_protection_enabled": bool(fast_profit_enabled),
            "fast_profit_trigger_r": float(fast_profit_trigger),
            "fast_profit_window_seconds": int(fast_profit_window),
            "fast_profit_lock_r": float(fast_profit_lock),
            "force_exit_minutes_before_close": int(close_minutes),
            "profit_lock_enabled": bool(profit_lock_enabled),
            "profit_lock_ladder": rows,
        })
        _save_and_reload(project_root, database, updated, "Exit and profit-lock settings saved.")


def _render_gex_data_form(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    gex = bundle["gex"]
    data = bundle["data"]
    with st.form("gex_data_form"):
        st.markdown("#### GEX model")
        a1, a2, a3, a4 = st.columns(4)
        gex_enabled = a1.checkbox("Enable GEX context", bool(gex.get("enabled", True)))
        a2.checkbox("GEX hard veto disabled", value=False, disabled=True, help="Decision Architecture v2 never allows a modeled GEX wall to independently block observable price action.")
        decision_dte = a3.number_input("Decision GEX max DTE", 0, 365, int(gex.get("decision_maximum_dte", 7)), 1)
        dashboard_dte = a4.number_input("Dashboard GEX max DTE", 0, 730, int(gex.get("dashboard_maximum_dte", 30)), 1)
        b1, b2, b3, b4 = st.columns(4)
        min_oi = b1.number_input("GEX minimum open interest", 0, 1000000, int(gex.get("minimum_open_interest", 25)), 25)
        multiplier = b2.number_input("Contract multiplier", 1, 10000, int(gex.get("contract_multiplier", 100)), 1)
        move_fraction = b3.number_input("GEX move fraction", 0.0001, 1.0, float(gex.get("move_fraction", 0.01)), 0.001, format="%.4f")
        neutral_band = b4.number_input("Neutral band ($)", 0.0, 10000000000.0, float(gex.get("neutral_band_dollars", 5000000)), 1000000.0)
        c1, c2, c3, c4 = st.columns(4)
        wall_buffer = c1.number_input("Wall buffer (ATR)", 0.0, 10.0, float(gex.get("wall_buffer_atr_multiple", 0.1)), 0.05)
        room_to_wall = c2.number_input("Minimum room to wall (ATR)", 0.0, 20.0, float(gex.get("minimum_room_to_wall_atr", 0.35)), 0.05)
        rate = c3.number_input("Risk-free rate", -0.5, 1.0, float(gex.get("risk_free_rate", 0.04)), 0.005, format="%.4f")
        dividend = c4.number_input("Dividend yield", 0.0, 1.0, float(gex.get("dividend_yield", 0.006)), 0.001, format="%.4f")
        d1, d2, d3, d4 = st.columns(4)
        zero_grid = d1.number_input("Zero-gamma grid (%)", 0.01, 5.0, float(gex.get("zero_gamma_grid_percent", 0.12)), 0.01)
        zero_step = d2.number_input("Zero-gamma step ($)", 0.01, 10.0, float(gex.get("zero_gamma_step_dollars", 0.25)), 0.05)
        slope_step = d3.number_input("Gamma-slope step ($)", 0.01, 20.0, float(gex.get("gamma_slope_step_dollars", 1.0)), 0.25)
        iv_coverage = d4.number_input("Minimum IV coverage (%)", 0.0, 100.0, float(gex.get("minimum_iv_coverage_for_zero_gamma_percent", 50.0)), 5.0)

        st.markdown("#### Market data")
        e1, e2, e3 = st.columns(3)
        primary = e1.text_input("Primary symbol", str(data.get("primary_symbol", "QQQ")))
        spx_proxy = e2.text_input("SPX proxy", str(data.get("spx_proxy_symbol", "SPY")))
        health_symbols = e3.text_input("Market-health symbols", ",".join(data.get("market_health_symbols", ["QQQ", "SPY", "DIA", "IWM"])))
        f1, f2, f3 = st.columns(3)
        vix_symbols = f1.text_input("VIX quote symbols", ",".join(data.get("vix_quote_symbols", ["$VIX", "VIX"])))
        one_days = f2.number_input("1m lookback days", 1, 60, int(data.get("one_minute_lookback_days", 5)), 1)
        five_days = f3.number_input("5m lookback days", 1, 120, int(data.get("five_minute_lookback_days", 10)), 1)
        g1, g2, g3, g4 = st.columns(4)
        extended_hours = g1.checkbox("Include extended hours", bool(data.get("include_extended_hours", False)))
        minimum_candles = g2.number_input("Minimum candles", 5, 10000, int(data.get("minimum_candles", 20)), 5)
        one_age = g3.number_input("1m candle max age (sec)", 1, 3600, int(data.get("max_one_minute_candle_age_seconds", 180)), 10)
        five_age = g4.number_input("5m candle max age (sec)", 1, 7200, int(data.get("max_five_minute_candle_age_seconds", 600)), 30)
        h1, h2, h3 = st.columns(3)
        deviation = h1.number_input("Maximum data-price deviation (%)", 0.01, 20.0, float(data.get("max_price_deviation_percent", 0.5)), 0.05)
        pivot_left = h2.number_input("Structure pivot left bars", 1, 20, int(data.get("structure_pivot_left_bars", 2)), 1)
        pivot_right = h3.number_input("Structure pivot right bars", 1, 20, int(data.get("structure_pivot_right_bars", 2)), 1)
        i1, i2, i3, i4 = st.columns(4)
        thirty_days = i1.number_input("30m context lookback days", 10, 180, int(data.get("thirty_minute_lookback_days", 60)), 5)
        daily_days = i2.number_input("Daily context lookback days", 400, 3000, int(data.get("daily_lookback_days", 1100)), 50)
        context_refresh = i3.number_input("HTF refresh seconds", 60, 3600, int(data.get("higher_timeframe_refresh_seconds", 300)), 60)
        premarket_levels = i4.checkbox("Use premarket high/low", bool(data.get("premarket_levels_enabled", True)))

        submitted = st.form_submit_button("Save GEX and market-data settings", type="primary", width="stretch")
    if submitted:
        updated = deepcopy(bundle)
        updated["gex"].update({
            "enabled": bool(gex_enabled),
            "hard_filter_enabled": False,
            "decision_maximum_dte": int(decision_dte),
            "dashboard_maximum_dte": int(dashboard_dte),
            "maximum_dte": int(decision_dte),
            "minimum_open_interest": int(min_oi),
            "contract_multiplier": int(multiplier),
            "move_fraction": float(move_fraction),
            "neutral_band_dollars": float(neutral_band),
            "wall_buffer_atr_multiple": float(wall_buffer),
            "minimum_room_to_wall_atr": float(room_to_wall),
            "risk_free_rate": float(rate),
            "dividend_yield": float(dividend),
            "zero_gamma_grid_percent": float(zero_grid),
            "zero_gamma_step_dollars": float(zero_step),
            "gamma_slope_step_dollars": float(slope_step),
            "minimum_iv_coverage_for_zero_gamma_percent": float(iv_coverage),
        })
        updated["data"].update({
            "primary_symbol": primary.strip().upper(),
            "spx_proxy_symbol": spx_proxy.strip().upper(),
            "market_health_symbols": _csv_strings(health_symbols),
            "vix_quote_symbols": _csv_strings(vix_symbols, uppercase=False),
            "one_minute_lookback_days": int(one_days),
            "five_minute_lookback_days": int(five_days),
            "include_extended_hours": bool(extended_hours),
            "minimum_candles": int(minimum_candles),
            "max_one_minute_candle_age_seconds": int(one_age),
            "max_five_minute_candle_age_seconds": int(five_age),
            "max_price_deviation_percent": float(deviation),
            "structure_pivot_left_bars": int(pivot_left),
            "structure_pivot_right_bars": int(pivot_right),
            "thirty_minute_lookback_days": int(thirty_days),
            "daily_lookback_days": int(daily_days),
            "higher_timeframe_refresh_seconds": int(context_refresh),
            "premarket_levels_enabled": bool(premarket_levels),
        })
        _save_and_reload(project_root, database, updated, "GEX and market-data settings saved.")


def _render_advanced_json(project_root: Path, database: Any, bundle: dict[str, dict[str, Any]]) -> None:
    st.warning("Advanced mode exposes every raw setting. Invalid JSON or incompatible values will be rejected before files are changed.")
    with st.form("advanced_json_form"):
        edited: dict[str, str] = {}
        for name in CONFIG_NAMES:
            edited[name] = st.text_area(
                f"{name}.json",
                json.dumps(bundle[name], indent=2),
                height=280,
                key=f"raw_json_{name}",
            )
        submitted = st.form_submit_button("Validate and save all JSON", type="primary", width="stretch")
    if submitted:
        candidate: dict[str, dict[str, Any]] = {}
        try:
            for name, raw in edited.items():
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError(f"{name}.json must contain a JSON object")
                candidate[name] = value
        except Exception as exc:
            st.error(str(exc))
            return
        _save_and_reload(project_root, database, candidate, "Advanced configuration saved.")

    with st.expander("Complete active configuration table", expanded=False):
        rows: list[dict[str, Any]] = []
        for section, values in bundle.items():
            _flatten_config(rows, section, values)
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=520)


def _save_and_reload(project_root: Path, database: Any, candidate: dict[str, dict[str, Any]], success_message: str) -> None:
    errors = validate_bundle(candidate)
    if errors:
        for error in errors:
            st.error(error)
        return
    try:
        save_bundle(project_root, candidate)
        database.set_state("active_config_profile", "Custom")
        st.success(success_message)
        st.rerun()
    except Exception as exc:
        st.error(str(exc))


def _csv_strings(value: str, uppercase: bool = True) -> list[str]:
    output = []
    for item in str(value).split(","):
        item = item.strip()
        if item:
            output.append(item.upper() if uppercase else item)
    return output


def _choice_index(options: list[str], value: str) -> int:
    try:
        return options.index(value)
    except ValueError:
        return 0


def _slug(value: str) -> str:
    return "_".join(str(value).lower().split())


def _flatten_config(rows: list[dict[str, Any]], prefix: str, value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _flatten_config(rows, f"{prefix}.{key}", child)
    elif isinstance(value, list):
        rows.append({"Setting": prefix, "Value": json.dumps(value)})
    else:
        rows.append({"Setting": prefix, "Value": str(value)})
