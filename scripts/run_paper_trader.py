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
from lmc_agent_trader.simulation import PaperTradingEngine
from lmc_agent_trader.storage import Database
from lmc_agent_trader.strategy import evaluate_shadow_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the automatic paper trader without the browser dashboard.")
    parser.add_argument("--once", action="store_true", help="Run one market/paper cycle and stop")
    parser.add_argument("--interval", type=int, default=None, help="Polling interval in seconds")
    args = parser.parse_args()

    settings = Settings.from_env()
    if settings.trading_mode.value != "SIMULATED":
        print("TRADING_MODE must be SIMULATED. No action taken.", file=sys.stderr)
        return 2
    interval = max(30, args.interval or settings.shadow_poll_seconds)
    risk = load_json(settings.risk_config_path)
    strategy = load_json(settings.strategy_config_path)
    options = load_json(settings.option_config_path)
    gex = load_json(settings.gex_config_path)
    simulation = load_json(settings.simulation_config_path)
    data = load_json(settings.data_config_path)
    broker = SchwabBroker(settings) if settings.broker_provider == "schwab" else MockBroker()
    data_engine = MarketDataEngine(broker, risk, data, options, gex)
    database = Database(settings.database_path)
    paper_engine = PaperTradingEngine(database, risk, simulation, options, strategy)

    print("Latino Market Club — Agent Trader v1.8.12.2 — automatic paper engine")
    print(f"Provider: {settings.broker_provider}; interval: {interval}s")
    print("SIMULATED ONLY: no broker order methods exist.")
    print("Do not also enable dashboard Auto while this runner is active.")
    print("Press Control+C to stop.\n")

    while True:
        started = time.monotonic()
        try:
            snapshot = data_engine.collect()
            kill = database.get_state("kill_switch", "false").lower() == "true"
            paper_enabled = database.get_state("paper_automation", "true").lower() == "true"
            try:
                brain_state = json.loads(database.get_state("market_structure_brain", "{}"))
            except Exception:
                brain_state = {}
            decision = evaluate_shadow_snapshot(
                snapshot, risk, strategy, kill_switch_active=kill, gex_config=gex,
                brain_state=brain_state if isinstance(brain_state, dict) else {},
            )
            if decision.market_brain_state:
                database.set_state("market_structure_brain", json.dumps(decision.market_brain_state, default=str))
            database.record_market_snapshot(snapshot)
            database.record_agent_decision(decision)
            result = paper_engine.process(
                snapshot,
                decision,
                data_engine.last_option_chain,
                kill_switch_active=kill,
                enabled=paper_enabled,
            )
            try:
                record_research_cycle(
                    database, snapshot, decision, result,
                    strategy_config=strategy, simulation_config=simulation,
                    config_bundle={"risk": risk, "strategy": strategy, "simulation": simulation, "options": options, "gex": gex, "data": data},
                )
            except Exception as research_exc:
                print(f"RESEARCH RECORDER ERROR: {research_exc}", file=sys.stderr)
            position = database.get_open_paper_trade()
            position_text = "FLAT" if position is None else f"{position.side} {position.option_symbol} P&L ${position.unrealized_pnl:+.2f}"
            print(
                f"{snapshot.collected_at.isoformat()} | DATA {'PASS' if snapshot.ready_for_analysis else 'BLOCK'} | "
                f"AGENT {decision.action:<10} | PAPER {result.action:<18} | {position_text}"
            )
            if result.blockers:
                print("  BLOCKERS: " + "; ".join(result.blockers))
        except KeyboardInterrupt:
            print("\nStopped by user.")
            return 0
        except Exception as exc:
            print(f"PAPER CYCLE ERROR: {exc}", file=sys.stderr)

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
