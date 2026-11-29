#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fcntl
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader.settings import Settings
from lmc_agent_trader.token_lifecycle import (
    clear_schwab_token_rejection,
    format_token_status,
    inspect_schwab_token,
)


def _acquire_engine_lock(settings: Settings):
    lock_path = settings.realtime_state_path.parent / "realtime_engine.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or renew the Schwab OAuth token.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace the existing token with a newly authorized token.",
    )
    args = parser.parse_args()

    settings = Settings.from_env()
    if not settings.schwab_credentials_present:
        print("ERROR: SCHWAB_APP_KEY and SCHWAB_APP_SECRET are missing from .env")
        return 1

    engine_lock = _acquire_engine_lock(settings)
    if engine_lock is None:
        print("ERROR: Agent Trader is running.")
        print("Stop it with Control+C before re-authorizing Schwab.")
        print("This prevents two processes from refreshing the same token file.")
        return 2

    try:
        from schwab import auth
    except ImportError:
        print("ERROR: schwab-py is not installed. Run SETUP_AND_START.command first.")
        return 1

    token_path = settings.schwab_token_path
    token_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = token_path.with_name(token_path.name + ".reauth-backup")

    if token_path.exists() and not args.force:
        status = inspect_schwab_token(token_path)
        print(format_token_status(status))
        print("The token already exists. Use REAUTHORIZE_SCHWAB.command to replace it safely.")
        return 0

    if backup_path.exists():
        backup_path.unlink()
    if token_path.exists():
        os.replace(token_path, backup_path)
        os.chmod(backup_path, 0o600)

    print("Starting explicit Schwab re-authorization...")
    print(f"Callback URL: {settings.schwab_callback_url}")
    print("A browser window will open. Log in, approve access, and finish the callback.")
    print("The prior token will be restored automatically if authorization fails.")

    try:
        client = auth.client_from_login_flow(
            settings.schwab_app_key,
            settings.schwab_app_secret,
            settings.schwab_callback_url,
            str(token_path),
            enforce_enums=True,
            interactive=True,
        )
        if token_path.exists():
            os.chmod(token_path, 0o600)

        response = client.get_quote("QQQ")
        response.raise_for_status()
        status = inspect_schwab_token(token_path)
        if not status.usable:
            raise RuntimeError(f"New token failed lifecycle validation: {status.detail}")
    except Exception as exc:
        try:
            if token_path.exists():
                token_path.unlink()
            if backup_path.exists():
                os.replace(backup_path, token_path)
                os.chmod(token_path, 0o600)
        finally:
            print(f"ERROR: Schwab re-authorization failed: {exc}")
            print("The previous token was restored when available.")
        return 1

    if backup_path.exists():
        backup_path.unlink()
    # Only a newly issued token that has already passed a live QQQ request may
    # clear a prior terminal-auth rejection marker.
    clear_schwab_token_rejection(token_path)

    print("SUCCESS: Schwab OAuth token was renewed and a QQQ quote request succeeded.")
    print(format_token_status(status))
    print(f"Token saved locally at: {token_path}")
    print("Do not share that token file.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
