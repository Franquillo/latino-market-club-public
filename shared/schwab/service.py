from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


@dataclass(frozen=True)
class SchwabCredentials:
    app_key: str
    app_secret: str
    callback_url: str

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "SchwabCredentials":
        return cls(
            app_key=str(values.get("schwab_client_id") or values.get("schwab_app_key") or "").strip(),
            app_secret=str(values.get("schwab_client_secret") or values.get("schwab_app_secret") or "").strip(),
            callback_url=str(values.get("schwab_callback_url") or "").strip(),
        )

    def validate(self) -> None:
        missing = []
        if not self.app_key:
            missing.append("app key/client ID")
        if not self.app_secret:
            missing.append("client secret")
        if not self.callback_url:
            missing.append("callback URL")
        if missing:
            raise ValueError("Missing " + ", ".join(missing))
        validate_callback_url(self.callback_url)


@dataclass(frozen=True)
class SchwabTokenStatus:
    connected: bool
    managed: bool
    message: str


def _chmod_private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def validate_callback_url(callback_url: str) -> None:
    parsed = urlparse(str(callback_url or "").strip())
    if parsed.scheme != "https":
        raise ValueError("Schwab callback must use https://")
    if not parsed.hostname:
        raise ValueError("Schwab callback must include a host.")
    if parsed.hostname == "127.0.0.1":
        if parsed.port is None:
            raise ValueError("The local callback URL must include a port, normally :8182.")
        if parsed.port < 1024:
            raise ValueError("Use a local callback port above 1024, normally 8182.")


def _load_document(token_path: Path) -> dict[str, Any]:
    path = Path(token_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def token_is_managed(token_path: Path) -> bool:
    document = _load_document(Path(token_path))
    return isinstance(document.get("token"), dict) and "creation_timestamp" in document


def token_status(token_path: Path) -> SchwabTokenStatus:
    document = _load_document(Path(token_path))
    payload = document.get("token") if isinstance(document.get("token"), dict) else document
    if not isinstance(payload, dict) or not payload.get("access_token"):
        return SchwabTokenStatus(False, False, "Not authorized")
    managed = isinstance(document.get("token"), dict) and "creation_timestamp" in document
    if payload.get("refresh_token"):
        if managed:
            return SchwabTokenStatus(True, True, "Connected; schwab-py managed token will refresh access automatically.")
        return SchwabTokenStatus(True, False, "Connected with a legacy token; reauthorize to move to managed OAuth refresh.")
    return SchwabTokenStatus(True, managed, "Connected, but no refresh token is stored.")


def _auth_module():
    try:
        from schwab import auth
    except ImportError as exc:
        raise RuntimeError("schwab-py is not installed in this environment.") from exc
    return auth


def client_from_token_file(
    credentials: SchwabCredentials,
    token_path: Path,
    *,
    enforce_enums: bool = False,
):
    credentials.validate()
    path = Path(token_path)
    if not path.exists():
        raise RuntimeError("Schwab is not authorized; the token file is missing.")
    auth = _auth_module()
    client = auth.client_from_token_file(
        str(path),
        credentials.app_key,
        credentials.app_secret,
        enforce_enums=enforce_enums,
    )
    _chmod_private(path)
    return client


def managed_api_get(
    credentials: SchwabCredentials,
    token_path: Path,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
) -> Any:
    client = client_from_token_file(credentials, token_path, enforce_enums=False)
    response = client.session.get(
        url,
        headers={"Accept": "application/json"},
        params=dict(params or {}),
    )
    try:
        response.raise_for_status()
    except Exception as exc:
        status = getattr(response, "status_code", "unknown")
        body = getattr(response, "text", "")
        raise RuntimeError(f"Schwab API error ({status}): {body[:500]}") from exc
    return response.json()


def authorize_browser_assisted(
    credentials: SchwabCredentials,
    token_path: Path,
    *,
    verify_symbol: str = "QQQ",
    enforce_enums: bool = False,
    interactive: bool = True,
    callback_timeout: float = 300.0,
):
    """Create/replace a managed schwab-py token with rollback on failure.

    The caller owns UI/terminal messaging. This function owns token backup,
    browser-assisted OAuth, verification and private file permissions.
    """
    credentials.validate()
    token_path = Path(token_path)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = token_path.with_name(token_path.name + ".oauth-backup")
    if backup_path.exists():
        backup_path.unlink()
    if token_path.exists():
        os.replace(token_path, backup_path)
        _chmod_private(backup_path)

    auth = _auth_module()
    try:
        client = auth.client_from_login_flow(
            credentials.app_key,
            credentials.app_secret,
            credentials.callback_url,
            str(token_path),
            enforce_enums=enforce_enums,
            interactive=interactive,
            callback_timeout=callback_timeout,
        )
        response = client.get_quote(str(verify_symbol).upper().strip())
        response.raise_for_status()
        document = _load_document(token_path)
        payload = document.get("token") if isinstance(document.get("token"), dict) else {}
        if not isinstance(payload, dict) or not payload.get("access_token") or not payload.get("refresh_token"):
            raise RuntimeError("Schwab authorization did not create a complete managed access/refresh token pair.")
        _chmod_private(token_path)
    except Exception:
        try:
            if token_path.exists():
                token_path.unlink()
            if backup_path.exists():
                os.replace(backup_path, token_path)
                _chmod_private(token_path)
        finally:
            raise
    if backup_path.exists():
        backup_path.unlink()
    return client
