from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lmc_agent_trader.token_lifecycle import (
    inspect_schwab_token,
    is_terminal_schwab_auth_error,
    mark_schwab_token_rejected,
)


def write_token(path: Path, created: datetime) -> None:
    path.write_text(
        json.dumps(
            {
                "creation_timestamp": int(created.timestamp()),
                "token": {
                    "access_token": "redacted-test-value",
                    "refresh_token": "redacted-test-value",
                    "expires_in": 1800,
                },
            }
        )
    )


def test_missing_token_is_actionable(tmp_path: Path) -> None:
    status = inspect_schwab_token(tmp_path / "missing.json")
    assert status.state == "MISSING"
    assert status.usable is False
    assert "REAUTHORIZE_SCHWAB.command" in status.action


def test_healthy_token_reports_remaining_time(tmp_path: Path) -> None:
    now = datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc)
    path = tmp_path / "token.json"
    write_token(path, now - timedelta(days=2))
    status = inspect_schwab_token(path, now=now)
    assert status.state == "HEALTHY"
    assert status.usable is True
    assert status.startup_safe is True
    assert status.remaining_seconds == 5 * 24 * 60 * 60
    assert status.as_dict()["created_at"] is not None


def test_warning_and_urgent_thresholds(tmp_path: Path) -> None:
    now = datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc)
    path = tmp_path / "token.json"
    write_token(path, now - timedelta(days=5, hours=1))
    warning = inspect_schwab_token(path, now=now)
    assert warning.state == "WARNING"
    assert warning.action_required is False
    assert warning.startup_safe is True

    write_token(path, now - timedelta(days=6, hours=1))
    urgent = inspect_schwab_token(path, now=now)
    assert urgent.state == "URGENT"
    assert urgent.label == "REAUTHORIZE NOW"
    assert urgent.action_required is True
    assert urgent.startup_safe is False


def test_expired_and_invalid_tokens_are_blocked(tmp_path: Path) -> None:
    now = datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc)
    path = tmp_path / "token.json"
    write_token(path, now - timedelta(days=7, minutes=1))
    expired = inspect_schwab_token(path, now=now)
    assert expired.state == "EXPIRED"
    assert expired.usable is False
    assert expired.startup_safe is False

    path.write_text('{"token": {}}')
    invalid = inspect_schwab_token(path, now=now)
    assert invalid.state == "INVALID"
    assert invalid.usable is False
    assert invalid.startup_safe is False


def test_exact_schwab_invalid_grant_is_terminal_auth_error() -> None:
    error = (
        'unsupported_token_type: 400 Bad Request: '
        '"{\"error_description\":\"Refresh token is invalid, expired or revoked\",'
        '\"error\":\"invalid_grant\"}"'
    )
    assert is_terminal_schwab_auth_error(error) is True
    assert is_terminal_schwab_auth_error("temporary network timeout") is False


def test_server_rejection_overrides_remaining_age_countdown(tmp_path: Path) -> None:
    now = datetime(2026, 8, 18, 10, 55, tzinfo=timezone.utc)
    path = tmp_path / "token.json"
    write_token(path, now - timedelta(days=6, hours=9))
    before = inspect_schwab_token(path, now=now)
    assert before.state == "URGENT"
    assert 14 * 60 * 60 <= int(before.remaining_seconds or 0) <= 16 * 60 * 60

    mark_schwab_token_rejected(path)
    rejected = inspect_schwab_token(path, now=now)
    assert rejected.state == "REVOKED"
    assert rejected.label == "REAUTHORIZE NOW"
    assert rejected.usable is False
    assert rejected.startup_safe is False
    assert "countdown is no longer relevant" in rejected.detail


def test_rejection_marker_does_not_poison_new_oauth_token(tmp_path: Path) -> None:
    now = datetime(2026, 8, 18, 10, 55, tzinfo=timezone.utc)
    path = tmp_path / "token.json"
    write_token(path, now - timedelta(days=6, hours=9))
    mark_schwab_token_rejected(path)
    assert inspect_schwab_token(path, now=now).state == "REVOKED"

    write_token(path, now - timedelta(hours=1))
    renewed = inspect_schwab_token(path, now=now)
    assert renewed.state == "HEALTHY"
    assert renewed.usable is True
    assert renewed.startup_safe is True


def test_schwab_broker_marks_terminal_refresh_failure(tmp_path: Path) -> None:
    import sys
    from types import SimpleNamespace

    from lmc_agent_trader.broker.schwab import SchwabBroker
    from lmc_agent_trader.enums import TradingMode
    from lmc_agent_trader.settings import Settings

    now = datetime.now(timezone.utc)
    token_path = tmp_path / "token.json"
    write_token(token_path, now - timedelta(days=6, hours=9))
    config = tmp_path / "config.json"
    config.write_text("{}")
    settings = Settings(
        app_name="LMC", app_env="test", log_level="INFO", broker_provider="schwab",
        trading_mode=TradingMode.SIMULATED, schwab_app_key="key", schwab_app_secret="secret",
        schwab_callback_url="https://127.0.0.1:8182", schwab_token_path=token_path,
        schwab_account_hash="", enable_live_trading=False, live_unlock_phrase="",
        database_path=tmp_path / "db.sqlite", risk_config_path=config, strategy_config_path=config,
        data_config_path=config, option_config_path=config, gex_config_path=config, simulation_config_path=config,
        realtime_config_path=config, realtime_state_path=tmp_path / "state.json",
        snapshot_directory=tmp_path / "snapshots", shadow_poll_seconds=60,
    )

    class BadClient:
        def get_quote(self, _symbol):
            raise RuntimeError(
                'unsupported_token_type: 400 Bad Request: '
                '"{\"error_description\":\"Refresh token is invalid, expired or revoked\",'
                '\"error\":\"invalid_grant\"}"'
            )

    broker = SchwabBroker(settings)
    broker._client = BadClient()
    broker._client_generation = inspect_schwab_token(token_path, now=now).created_at
    try:
        broker.healthcheck()
    except RuntimeError as exc:
        assert "REAUTHORIZE_SCHWAB.command now" in str(exc)
    else:
        raise AssertionError("Expected terminal Schwab OAuth failure")

    assert inspect_schwab_token(token_path, now=now).state == "REVOKED"


def test_schwab_broker_loads_token_noninteractively(tmp_path: Path, monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    from lmc_agent_trader.broker.schwab import SchwabBroker
    from lmc_agent_trader.enums import TradingMode
    from lmc_agent_trader.settings import Settings

    now = datetime.now(timezone.utc)
    token_path = tmp_path / "token.json"
    write_token(token_path, now - timedelta(days=1))
    config = tmp_path / "config.json"
    config.write_text("{}")
    settings = Settings(
        app_name="LMC",
        app_env="test",
        log_level="INFO",
        broker_provider="schwab",
        trading_mode=TradingMode.SIMULATED,
        schwab_app_key="key",
        schwab_app_secret="secret",
        schwab_callback_url="https://127.0.0.1:8182",
        schwab_token_path=token_path,
        schwab_account_hash="",
        enable_live_trading=False,
        live_unlock_phrase="",
        database_path=tmp_path / "db.sqlite",
        risk_config_path=config,
        strategy_config_path=config,
        data_config_path=config,
        option_config_path=config,
        gex_config_path=config,
        simulation_config_path=config,
        realtime_config_path=config,
        realtime_state_path=tmp_path / "state.json",
        snapshot_directory=tmp_path / "snapshots",
        shadow_poll_seconds=60,
    )

    calls = []
    fake_client = object()

    def client_from_token_file(*args, **kwargs):
        calls.append((args, kwargs))
        return fake_client

    monkeypatch.setitem(sys.modules, "schwab", SimpleNamespace(auth=SimpleNamespace(client_from_token_file=client_from_token_file)))
    broker = SchwabBroker(settings)
    assert broker.get_raw_client() is fake_client
    assert len(calls) == 1
    assert calls[0][0][0] == str(token_path)


def test_schwab_broker_reloads_client_after_new_oauth_generation(tmp_path: Path, monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    from lmc_agent_trader.broker.schwab import SchwabBroker
    from lmc_agent_trader.enums import TradingMode
    from lmc_agent_trader.settings import Settings

    token_path = tmp_path / "token.json"
    config = tmp_path / "config.json"
    config.write_text("{}")
    first_created = datetime.now(timezone.utc) - timedelta(hours=2)
    write_token(token_path, first_created)
    settings = Settings(
        app_name="LMC", app_env="test", log_level="INFO", broker_provider="schwab",
        trading_mode=TradingMode.SIMULATED, schwab_app_key="key", schwab_app_secret="secret",
        schwab_callback_url="https://127.0.0.1:8182", schwab_token_path=token_path,
        schwab_account_hash="", enable_live_trading=False, live_unlock_phrase="",
        database_path=tmp_path / "db.sqlite", risk_config_path=config, strategy_config_path=config,
        data_config_path=config, option_config_path=config, gex_config_path=config, simulation_config_path=config,
        realtime_config_path=config, realtime_state_path=tmp_path / "state.json",
        snapshot_directory=tmp_path / "snapshots", shadow_poll_seconds=60,
    )

    clients = [object(), object()]
    calls = []
    def client_from_token_file(*args, **kwargs):
        calls.append((args, kwargs))
        return clients[len(calls)-1]

    monkeypatch.setitem(sys.modules, "schwab", SimpleNamespace(auth=SimpleNamespace(client_from_token_file=client_from_token_file)))
    broker = SchwabBroker(settings)
    assert broker.get_raw_client() is clients[0]
    assert broker.get_raw_client() is clients[0]
    assert len(calls) == 1

    # Full OAuth writes a new creation_timestamp; a 30-minute access refresh does not.
    write_token(token_path, datetime.now(timezone.utc))
    assert broker.get_raw_client() is clients[1]
    assert len(calls) == 2
