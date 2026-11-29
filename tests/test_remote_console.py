from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from lmc_agent_trader import __version__
from lmc_agent_trader.enums import TradingMode
from lmc_agent_trader.settings import Settings
from lmc_agent_trader.storage.database import Database
from lmc_agent_trader.ui.remote_console import build_remote_payload


def make_settings(tmp_path: Path) -> Settings:
    config = tmp_path / "config.json"
    config.write_text("{}")
    state = tmp_path / "runtime" / "realtime_state.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        json.dumps(
            {
                "version": __version__,
                "engine": {
                    "status": "LIVE",
                    "last_action": "HOLD",
                    "last_paper_action": "FLAT",
                    "last_decision_latency_ms": 125.5,
                    "last_stream_message_at": datetime.now(timezone.utc).isoformat(),
                },
                "equities": {"QQQ": {"last": 500.25, "age_ms": 250}},
                "options": {},
                "candles": {"QQQ": {"items": [], "updated_at": datetime.now(timezone.utc).isoformat()}},
                "selected_contracts": {"call": None, "put": None},
                "selection_diagnostics": {"call": ["Dollar spread is too wide"], "put": []},
                "context": {"age_ms": 5000, "last_refresh_duration_ms": 825.5},
                "health": {"ready": True, "blockers": []},
            }
        )
    )
    return Settings(
        app_name="LMC",
        app_env="test",
        log_level="INFO",
        broker_provider="mock",
        trading_mode=TradingMode.SIMULATED,
        schwab_app_key="",
        schwab_app_secret="",
        schwab_callback_url="https://127.0.0.1:8182",
        schwab_token_path=tmp_path / "token.json",
        schwab_account_hash="",
        enable_live_trading=False,
        live_unlock_phrase="",
        database_path=tmp_path / "trader.db",
        risk_config_path=config,
        strategy_config_path=config,
        data_config_path=config,
        option_config_path=config,
        gex_config_path=config,
        simulation_config_path=config,
        realtime_config_path=config,
        realtime_state_path=state,
        snapshot_directory=tmp_path / "snapshots",
        shadow_poll_seconds=60,
    )


def test_remote_payload_without_position(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_path)
    payload = build_remote_payload(settings, database, started_monotonic=time.monotonic() - 10)
    assert payload["version"] == __version__
    assert payload["state"]["engine"]["status"] == "LIVE"
    assert payload["position"] is None
    assert payload["performance"]["closed_trades"] == 0
    assert payload["server_health"]["live_orders_locked"] is True
    assert payload["server_health"]["rest_refresh_duration_ms"] == 825.5
    assert payload["server_health"]["stream_message_age_ms"] is not None
    assert payload["server_health"]["chart_update_age_ms"] is not None
    assert payload["server_health"]["schwab_auth"]["state"] == "MISSING"
    assert payload["state"]["selection_diagnostics"]["call"] == ["Dollar spread is too wide"]


def test_remote_payload_has_one_consolidated_position(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_path)
    now = datetime.now(timezone.utc)
    database.open_paper_trade(
        side="PUT",
        option_symbol="QQQ_TEST_PUT",
        option_description="QQQ test put",
        strike=500.0,
        expiration_date=now.date().isoformat(),
        days_to_expiration=0,
        quantity=2,
        opened_at=now,
        trading_date_et=now.date().isoformat(),
        trading_week_et="2026-W32",
        entry_underlying_price=500.0,
        entry_option_price=1.50,
        initial_stop_option_price=1.10,
        target_option_price=2.30,
        entry_reason="test",
        max_risk_dollars=80.0,
        entry_fee=0.0,
        option_bid=1.50,
        option_ask=1.52,
        quote_at=now,
        setup_name="MARKET_STRUCTURE_BRAIN",
        regime_name="BEAR_IMPULSE",
        regime_confidence=90.0,
    )
    state = json.loads(settings.realtime_state_path.read_text())
    state["options"]["QQQ_TEST_PUT"] = {"bid": 1.90, "ask": 1.92, "age_ms": 300}
    state["selected_contracts"]["put"] = "QQQ_TEST_PUT"
    settings.realtime_state_path.write_text(json.dumps(state))

    payload = build_remote_payload(settings, database, started_monotonic=time.monotonic() - 10)
    position = payload["position"]
    assert position is not None
    assert position["side"] == "PUT"
    assert position["current_option_bid"] == 1.90
    assert position["unrealized_pnl"] == 80.0
    assert position["r_multiple"] == 1.0
    assert len(payload["recent_trades"]) == 1
    assert payload["recent_events"][0]["event_type"] == "ENTRY"


def test_remote_web_assets_are_present() -> None:
    root = Path(__file__).resolve().parents[1] / "web" / "remote"
    for name in ("index.html", "styles.css", "app.js", "manifest.webmanifest", "sw.js", "icon.svg"):
        assert (root / name).is_file(), name
    html = (root / "index.html").read_text()
    script = (root / "app.js").read_text()
    assert "healthStream" in html and "healthRest" in html and "healthCpu" in html
    assert "groupedEvents" in script and "repeats grouped" in script
    assert "callReason" in html and "putReason" in html
    assert "dateTime" in script and "month} ${parts.day} ${parts.year}" in script
