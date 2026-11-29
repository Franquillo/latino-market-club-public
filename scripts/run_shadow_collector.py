from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader.broker import MockBroker, SchwabBroker
from lmc_agent_trader.config import load_json
from lmc_agent_trader.data import MarketDataEngine
from lmc_agent_trader.settings import Settings
from lmc_agent_trader.research import record_research_cycle
from lmc_agent_trader.storage import Database
from lmc_agent_trader.strategy import evaluate_shadow_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Continuously collect read-only market snapshots. No order methods exist."
    )
    parser.add_argument("--once", action="store_true", help="Collect one snapshot and stop")
    parser.add_argument("--interval", type=int, default=None, help="Polling interval in seconds")
    args = parser.parse_args()

    settings = Settings.from_env()
    interval = max(30, args.interval or settings.shadow_poll_seconds)
    broker = SchwabBroker(settings) if settings.broker_provider == "schwab" else MockBroker()
    risk_config = load_json(settings.risk_config_path)
    strategy_config = load_json(settings.strategy_config_path)
    gex_config = load_json(settings.gex_config_path)
    simulation_config = load_json(settings.simulation_config_path)
    data_config = load_json(settings.data_config_path)
    option_config = load_json(settings.option_config_path)
    engine = MarketDataEngine(
        broker,
        risk_config,
        data_config,
        option_config,
        gex_config,
    )
    database = Database(settings.database_path)

    print("Latino Market Club — Agent Trader v1.8.12.2 shadow-only collector")
    print(f"Provider: {settings.broker_provider}; interval: {interval}s")
    print("READ ONLY: no order submission, replacement, or cancellation code exists.")
    print("Press Control+C to stop.\n")

    while True:
        started = time.monotonic()
        try:
            snapshot = engine.collect()
            kill_switch = database.get_state("kill_switch", "false").lower() == "true"
            try:
                brain_state = json.loads(database.get_state("market_structure_brain", "{}"))
            except Exception:
                brain_state = {}
            decision = evaluate_shadow_snapshot(
                snapshot, risk_config, strategy_config, kill_switch_active=kill_switch, gex_config=gex_config,
                brain_state=brain_state if isinstance(brain_state, dict) else {},
            )
            if decision.market_brain_state:
                database.set_state("market_structure_brain", json.dumps(decision.market_brain_state, default=str))
            database.record_market_snapshot(snapshot)
            database.record_agent_decision(decision)
            try:
                record_research_cycle(
                    database, snapshot, decision, None,
                    strategy_config=strategy_config, simulation_config=simulation_config,
                    config_bundle={"risk": risk_config, "strategy": strategy_config, "simulation": simulation_config, "options": option_config, "gex": gex_config, "data": data_config},
                )
            except Exception as research_exc:
                print(f"RESEARCH RECORDER ERROR: {research_exc}", file=sys.stderr)
            print(
                f"{snapshot.collected_at.isoformat()} | {snapshot.market_session:<11} | "
                f"QQQ {snapshot.qqq_quote.price:>8.2f} | "
                f"DATA {'PASS' if snapshot.ready_for_analysis else 'BLOCK'} | "
                f"AGENT {decision.action:<10} | {decision.confidence:>5.1f}%"
            )
            for check in snapshot.checks:
                if check.critical and not check.passed:
                    print(f"  BLOCK: {check.name} — {check.detail}")
        except KeyboardInterrupt:
            print("\nStopped by user.")
            return 0
        except Exception as exc:
            print(f"COLLECTION ERROR: {exc}", file=sys.stderr)

        if args.once:
            return 0
        elapsed = time.monotonic() - started
        try:
            time.sleep(max(1.0, interval - elapsed))
        except KeyboardInterrupt:
            print("\nStopped by user.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
