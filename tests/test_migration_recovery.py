from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATOR = ROOT / "scripts" / "migrate_from_previous.sh"
ENV_EXAMPLE = ROOT / ".env.example"


def _install(base: Path, version: str) -> Path:
    root = base / f"latino-market-club-agent-trader-v{version}"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(MIGRATOR, root / "scripts" / "migrate_from_previous.sh")
    shutil.copy2(ENV_EXAMPLE, root / ".env.example")
    return root


def _write_env(path: Path, **values: str) -> None:
    lines = [f"{key}={value}" for key, value in values.items()]
    path.write_text("\n".join(lines) + "\n")


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _run(target: Path, home: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run(
        ["bash", str(target / "scripts" / "migrate_from_previous.sh")],
        cwd=target,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )


def test_migration_searches_older_agent_installs_for_credentials_and_token(tmp_path: Path) -> None:
    target = _install(tmp_path, "1.8.12.1")
    newest = _install(tmp_path, "1.8.12")
    older = _install(tmp_path, "1.8.11")

    _write_env(
        newest / ".env",
        BROKER_PROVIDER="mock",
        SCHWAB_APP_KEY="",
        SCHWAB_APP_SECRET="",
        SCHWAB_CALLBACK_URL="https://127.0.0.1:8182",
        TRADING_MODE="SHADOW",
        ENABLE_LIVE_TRADING="true",
        LIVE_UNLOCK_PHRASE="should-not-survive",
    )
    _write_env(
        older / ".env",
        BROKER_PROVIDER="schwab",
        SCHWAB_APP_KEY="older-key",
        SCHWAB_APP_SECRET="older-secret",
        SCHWAB_CALLBACK_URL="https://127.0.0.1:8182",
        SCHWAB_ACCOUNT_HASH="older-account",
    )
    token = older / "data" / "tokens" / "schwab_token.json"
    token.parent.mkdir(parents=True)
    token.write_text('{"access_token":"agent-only","refresh_token":"older-refresh"}\n')

    result = _run(target, tmp_path / "home")
    migrated = _read_env(target / ".env")

    assert f"Migrating private settings and research data from: {newest}" in result.stdout
    assert "Schwab OAuth token migrated from latino-market-club-agent-trader-v1.8.11." in result.stdout
    assert migrated["SCHWAB_APP_KEY"] == "older-key"
    assert migrated["SCHWAB_APP_SECRET"] == "older-secret"
    assert migrated["SCHWAB_ACCOUNT_HASH"] == "older-account"
    assert migrated["TRADING_MODE"] == "SIMULATED"
    assert migrated["ENABLE_LIVE_TRADING"] == "false"
    assert migrated["LIVE_UNLOCK_PHRASE"] == ""
    assert (target / "data" / "tokens" / "schwab_token.json").read_text() == token.read_text()


def test_previous_install_discovery_understands_four_part_hotfix_versions(tmp_path: Path) -> None:
    target = _install(tmp_path, "1.8.12.2")
    hotfix = _install(tmp_path, "1.8.12.1")
    older = _install(tmp_path, "1.8.12")
    _write_env(hotfix / ".env", APP_NAME="from-hotfix")
    _write_env(older / ".env", APP_NAME="from-older")

    result = _run(target, tmp_path / "home")
    migrated = _read_env(target / ".env")

    assert f"Migrating private settings and research data from: {hotfix}" in result.stdout
    assert migrated["APP_NAME"] == "from-hotfix"


def _write_research_db(path: Path, *, dates: list[str], managed_per_day: int = 1, opportunities_per_day: int = 2, snapshots: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE paper_trades (id INTEGER PRIMARY KEY, trading_date_et TEXT);
            CREATE TABLE shadow_trades (id INTEGER PRIMARY KEY, trading_date_et TEXT);
            CREATE TABLE opportunity_records (id INTEGER PRIMARY KEY, trading_date_et TEXT);
            CREATE TABLE market_snapshots (id INTEGER PRIMARY KEY, collected_at TEXT);
            """
        )
        trade_id = 1
        opportunity_id = 1
        for day in dates:
            for _ in range(managed_per_day):
                connection.execute("INSERT INTO paper_trades VALUES (?, ?)", (trade_id, day))
                trade_id += 1
            for _ in range(opportunities_per_day):
                connection.execute("INSERT INTO opportunity_records VALUES (?, ?)", (opportunity_id, day))
                opportunity_id += 1
        for index in range(snapshots):
            connection.execute("INSERT INTO market_snapshots VALUES (?, ?)", (index + 1, f"2026-08-19T15:{index:02d}:00+00:00"))


def test_migration_chooses_richest_historical_database_not_immediate_previous(tmp_path: Path) -> None:
    target = _install(tmp_path, "1.8.12.2")
    newest = _install(tmp_path, "1.8.12.1")
    sparse = _install(tmp_path, "1.8.12")
    rich = _install(tmp_path, "1.8.9")

    _write_env(newest / ".env", APP_NAME="newest")
    _write_research_db(sparse / "data" / "lmc_agent_trader.db", dates=[], snapshots=50)
    _write_research_db(
        rich / "data" / "lmc_agent_trader.db",
        dates=["2026-08-10", "2026-08-11", "2026-08-12", "2026-08-13", "2026-08-14", "2026-08-17", "2026-08-18", "2026-08-19"],
        managed_per_day=2,
        opportunities_per_day=4,
        snapshots=10,
    )

    result = _run(target, tmp_path / "home")

    assert "VERIFIED historical recovery from latino-market-club-agent-trader-v1.8.9 · 8 sessions, 16 managed" in result.stdout
    target_db = target / "data" / "lmc_agent_trader.db"
    with sqlite3.connect(target_db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0] == 16
        assert connection.execute("SELECT COUNT(DISTINCT trading_date_et) FROM paper_trades").fetchone()[0] == 8


def test_sparse_newer_database_cannot_beat_multi_session_history_by_snapshot_volume(tmp_path: Path) -> None:
    target = _install(tmp_path, "1.8.12.2")
    sparse = _install(tmp_path, "1.8.12.1")
    rich = _install(tmp_path, "1.8.10")
    _write_env(sparse / ".env", APP_NAME="sparse")
    _write_research_db(sparse / "data" / "lmc_agent_trader.db", dates=["2026-08-19"], managed_per_day=0, opportunities_per_day=1, snapshots=5000)
    _write_research_db(rich / "data" / "lmc_agent_trader.db", dates=["2026-08-10", "2026-08-11", "2026-08-12"], managed_per_day=1, opportunities_per_day=1, snapshots=5)

    _run(target, tmp_path / "home")
    with sqlite3.connect(target / "data" / "lmc_agent_trader.db") as connection:
        days = [row[0] for row in connection.execute("SELECT trading_date_et FROM paper_trades ORDER BY trading_date_et")]
    assert days == ["2026-08-10", "2026-08-11", "2026-08-12"]
