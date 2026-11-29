from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import datetime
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


def json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def main() -> int:
    settings = Settings.from_env()
    broker = SchwabBroker(settings) if settings.broker_provider == "schwab" else MockBroker()
    risk_config = load_json(settings.risk_config_path)
    strategy_config = load_json(settings.strategy_config_path)
    data_config = load_json(settings.data_config_path)
    option_config = load_json(settings.option_config_path)
    gex_config = load_json(settings.gex_config_path)
    simulation_config = load_json(settings.simulation_config_path)
    engine = MarketDataEngine(
        broker,
        risk_config,
        data_config,
        option_config,
        gex_config,
    )
    snapshot = engine.collect()
    database = Database(settings.database_path)
    kill_switch = database.get_state("kill_switch", "false").lower() == "true"
    try:
        brain_state = json.loads(database.get_state("market_structure_brain", "{}"))
    except Exception:
        brain_state = {}
    decision = evaluate_shadow_snapshot(
        snapshot, risk_config, strategy_config, kill_switch_active=kill_switch,
        gex_config=gex_config, brain_state=brain_state if isinstance(brain_state, dict) else {},
    )
    if decision.market_brain_state:
        database.set_state("market_structure_brain", json.dumps(decision.market_brain_state, default=str))
    database.record_market_snapshot(snapshot)
    database.record_agent_decision(decision)
    record_research_cycle(
        database, snapshot, decision, None,
        strategy_config=strategy_config,
        simulation_config=simulation_config,
        config_bundle={"risk": risk_config, "strategy": strategy_config, "simulation": simulation_config, "options": option_config, "gex": gex_config, "data": data_config},
    )

    settings.snapshot_directory.mkdir(parents=True, exist_ok=True)
    filename = snapshot.collected_at.strftime("snapshot-%Y%m%dT%H%M%SZ.json")
    path = settings.snapshot_directory / filename
    path.write_text(
        json.dumps(asdict(snapshot), default=json_default, indent=2),
        encoding="utf-8",
    )

    print(f"Session: {snapshot.market_session}")
    print(f"QQQ: {snapshot.qqq_quote.price:.2f}")
    print(f"Data gate: {'PASS' if snapshot.ready_for_analysis else 'BLOCK'}")
    print(f"Agent: {decision.action} | {decision.bias} | {decision.confidence:.1f}%")
    for check in snapshot.checks:
        print(f"  {'PASS' if check.passed else 'BLOCK'} | {check.name}: {check.detail}")
    print(f"Saved: {path}")
    print("No orders were created, changed, canceled, or previewed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
