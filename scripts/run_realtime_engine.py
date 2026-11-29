from __future__ import annotations

import argparse
import asyncio
import atexit
import fcntl
import os
import signal
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader import __version__
from lmc_agent_trader.broker import MockBroker, SchwabBroker
from lmc_agent_trader.config import load_json
from lmc_agent_trader.data import MarketDataEngine
from lmc_agent_trader.logging_setup import configure_logging
from lmc_agent_trader.realtime import RealtimeStateStore, RealtimeTradingService
from lmc_agent_trader.settings import Settings
from lmc_agent_trader.simulation import PaperTradingEngine, ShadowTradingEngine
from lmc_agent_trader.storage import Database


async def async_main() -> int:
    parser = argparse.ArgumentParser(description="Run the persistent event-driven Schwab Streamer paper engine.")
    parser.add_argument("--mock", action="store_true", help="Use deterministic mock streaming regardless of .env provider")
    args = parser.parse_args()

    settings = Settings.from_env()
    if settings.trading_mode.value != "SIMULATED":
        print("TRADING_MODE must be SIMULATED. Live execution remains locked.", file=sys.stderr)
        return 2

    runtime_dir = settings.realtime_state_path.parent
    runtime_dir.mkdir(parents=True, exist_ok=True)
    lock_file = (runtime_dir / "realtime_engine.lock").open("w")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("A real-time engine is already running. Only one Schwab Streamer connection is allowed.", file=sys.stderr)
        return 3

    pid_path = runtime_dir / "realtime_engine.pid"
    pid_path.write_text(str(os.getpid()) + "\n")

    def cleanup_pid_file() -> None:
        try:
            if pid_path.exists() and pid_path.read_text().strip() == str(os.getpid()):
                pid_path.unlink()
        except OSError:
            pass

    atexit.register(cleanup_pid_file)

    configure_logging(settings.log_level, PROJECT_ROOT / "data/logs")
    risk = load_json(settings.risk_config_path)
    strategy = load_json(settings.strategy_config_path)
    options = load_json(settings.option_config_path)
    gex = load_json(settings.gex_config_path)
    simulation = load_json(settings.simulation_config_path)
    data = load_json(settings.data_config_path)
    realtime = load_json(settings.realtime_config_path)

    broker = MockBroker() if args.mock or settings.broker_provider != "schwab" else SchwabBroker(settings)
    data_engine = MarketDataEngine(broker, risk, data, options, gex)
    database = Database(settings.database_path)
    paper_engine = PaperTradingEngine(database, risk, simulation, options, strategy)
    shadow_engine = ShadowTradingEngine(database, simulation, options, strategy)
    state = RealtimeStateStore(settings.realtime_state_path, version=__version__)
    state.update_engine(provider="mock" if isinstance(broker, MockBroker) else "schwab", execution_mode="SIMULATED")
    service = RealtimeTradingService(
        broker=broker,
        data_engine=data_engine,
        database=database,
        paper_engine=paper_engine,
        shadow_engine=shadow_engine,
        risk_config=risk,
        strategy_config=strategy,
        option_config=options,
        gex_config=gex,
        simulation_config=simulation,
        data_config=data,
        realtime_config=realtime,
        state_store=state,
    )

    loop = asyncio.get_running_loop()
    stop_requested = asyncio.Event()

    def request_stop() -> None:
        stop_requested.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, request_stop)
        except NotImplementedError:
            pass

    print(f"Latino Market Club · Agent Trader v{__version__} REALTIME ENGINE")
    print(f"Provider: {broker.__class__.__name__}; state: {settings.realtime_state_path}")
    print("SIMULATED ONLY. One persistent Streamer connection; no live order calls.")

    runner = asyncio.create_task(service.run_forever())
    stopper = asyncio.create_task(stop_requested.wait())
    done, pending = await asyncio.wait([runner, stopper], return_when=asyncio.FIRST_COMPLETED)
    if stopper in done:
        await service.stop()
    for task in pending:
        task.cancel()
    try:
        await runner
    except asyncio.CancelledError:
        pass
    finally:
        cleanup_pid_file()
    return 0


def main() -> int:
    return asyncio.run(async_main())


if __name__ == "__main__":
    raise SystemExit(main())
