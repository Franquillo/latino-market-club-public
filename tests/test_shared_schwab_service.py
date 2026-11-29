from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from shared.schwab import (
    SchwabCredentials,
    authorize_browser_assisted,
    managed_api_get,
    token_is_managed,
    token_status,
    validate_callback_url,
)
import shared.schwab.service as service


def _credentials() -> SchwabCredentials:
    return SchwabCredentials("APP_KEY", "APP_SECRET", "https://127.0.0.1:8182")


def _managed_token(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "creation_timestamp": 1234567890,
                "token": {
                    "access_token": "ACCESS_TEST",
                    "refresh_token": "REFRESH_TEST",
                    "expires_at": 9999999999,
                },
            }
        ),
        encoding="utf-8",
    )


def test_callback_validation_accepts_local_https_port():
    validate_callback_url("https://127.0.0.1:8182")
    with pytest.raises(ValueError):
        validate_callback_url("http://127.0.0.1:8182")
    with pytest.raises(ValueError):
        validate_callback_url("https://127.0.0.1")


def test_credentials_support_alternate_and_agent_key_names():
    alternate = SchwabCredentials.from_mapping(
        {
            "schwab_client_id": "ALTERNATE_KEY",
            "schwab_client_secret": "ALTERNATE_SECRET",
            "schwab_callback_url": "https://127.0.0.1:8182",
        }
    )
    agent = SchwabCredentials.from_mapping(
        {
            "schwab_app_key": "AGENT_KEY",
            "schwab_app_secret": "AGENT_SECRET",
            "schwab_callback_url": "https://127.0.0.1:8182",
        }
    )
    assert alternate.app_key == "ALTERNATE_KEY"
    assert agent.app_key == "AGENT_KEY"


def test_managed_token_status_hides_token_values(tmp_path: Path):
    token_path = tmp_path / "token.json"
    _managed_token(token_path)
    assert token_is_managed(token_path)
    status = token_status(token_path)
    assert status.connected is True
    assert status.managed is True
    assert "schwab-py managed" in status.message
    assert "ACCESS_TEST" not in status.message
    assert "REFRESH_TEST" not in status.message


def test_managed_api_get_uses_schwab_client_session(monkeypatch, tmp_path: Path):
    token_path = tmp_path / "token.json"
    _managed_token(token_path)

    class Response:
        status_code = 200
        text = ""
        def raise_for_status(self):
            return None
        def json(self):
            return {"QQQ": {"quote": {"lastPrice": 700.0}}}

    calls = []
    class Session:
        def get(self, url, headers=None, params=None):
            calls.append((url, headers, params))
            return Response()

    fake_client = SimpleNamespace(session=Session())
    fake_auth = SimpleNamespace(
        client_from_token_file=lambda *args, **kwargs: fake_client
    )
    monkeypatch.setattr(service, "_auth_module", lambda: fake_auth)

    payload = managed_api_get(
        _credentials(),
        token_path,
        "https://api.schwabapi.com/marketdata/v1/quotes",
        params={"symbols": "QQQ"},
    )
    assert payload["QQQ"]["quote"]["lastPrice"] == 700.0
    assert calls[0][2] == {"symbols": "QQQ"}


def test_authorization_restores_previous_token_on_failure(monkeypatch, tmp_path: Path):
    token_path = tmp_path / "token.json"
    token_path.write_text("OLD_TOKEN_FILE", encoding="utf-8")

    def failing_login(*args, **kwargs):
        token_path.write_text("BROKEN_NEW_TOKEN", encoding="utf-8")
        raise RuntimeError("oauth failed")

    fake_auth = SimpleNamespace(client_from_login_flow=failing_login)
    monkeypatch.setattr(service, "_auth_module", lambda: fake_auth)

    with pytest.raises(RuntimeError, match="oauth failed"):
        authorize_browser_assisted(_credentials(), token_path)
    assert token_path.read_text(encoding="utf-8") == "OLD_TOKEN_FILE"
