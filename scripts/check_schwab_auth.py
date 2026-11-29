#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader.broker.schwab import SchwabBroker
from lmc_agent_trader.settings import Settings
from lmc_agent_trader.token_lifecycle import format_token_status, inspect_schwab_token


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect and optionally live-verify Schwab authorization.")
    parser.add_argument("--json", action="store_true", help="Print lifecycle status as JSON.")
    parser.add_argument(
        "--startup",
        action="store_true",
        help="Require a startup-safe lifecycle state and verify a live read-only QQQ request.",
    )
    args = parser.parse_args()

    settings = Settings.from_env()
    status = inspect_schwab_token(settings.schwab_token_path)

    if args.json:
        print(json.dumps(status.as_dict(), indent=2))
        return 0 if status.usable else 2

    print(format_token_status(status))
    print(status.action)

    if args.startup and not status.startup_safe:
        print("STARTUP BLOCKED: Schwab authorization must be renewed before the realtime engine starts.")
        return 2

    if args.startup:
        try:
            SchwabBroker(settings).healthcheck()
        except Exception as exc:
            observed = inspect_schwab_token(settings.schwab_token_path)
            if observed.state == "REVOKED":
                print(format_token_status(observed))
                print(observed.action)
                print("STARTUP BLOCKED: Schwab rejected the current refresh token.")
                return 4
            print(f"SCHWAB LIVE CHECK FAILED: {exc}")
            print("STARTUP BLOCKED: market data could not be validated. This is not automatically treated as an OAuth failure.")
            return 3
        print("Schwab live QQQ verification succeeded.")

    return 0 if status.usable else 2


if __name__ == "__main__":
    raise SystemExit(main())
