#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader.broker import SchwabBroker
from lmc_agent_trader.settings import Settings


def mask(value: str) -> str:
    return "****" + value[-4:] if value else ""


def main() -> int:
    settings = Settings.from_env()
    broker = SchwabBroker(settings)
    quote = broker.get_quote("QQQ")
    account_numbers = broker.get_account_numbers()
    chain = broker.get_option_chain("QQQ", strike_count=3)

    print(f"QQQ: {quote.price} | bid={quote.bid} | ask={quote.ask}")
    print("Accounts:")
    for item in account_numbers:
        print(
            json.dumps(
                {
                    "accountNumber": mask(str(item.get("accountNumber", ""))),
                    "hashPresent": bool(item.get("hashValue")),
                }
            )
        )
    print(
        json.dumps(
            {
                "chainStatus": chain.get("status"),
                "underlyingPrice": chain.get("underlyingPrice"),
                "numberOfContracts": chain.get("numberOfContracts"),
            },
            indent=2,
        )
    )
    print("READ-ONLY TEST PASSED. No orders were created, previewed, changed, or canceled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
