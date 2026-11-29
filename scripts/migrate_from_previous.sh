#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
TARGET_DIR="$(pwd)"
SOURCE_DIR="${1:-}"
CURRENT_VERSION="1.8.12.14"

PYTHON_BIN=""
if [[ -x "$TARGET_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$TARGET_DIR/.venv/bin/python"
fi
for candidate in python3.12 python3.11 python3.13 python3; do
  [[ -n "$PYTHON_BIN" ]] && break
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python 3.11 or newer is required for migration."
  exit 1
fi

find_previous_install() {
  "$PYTHON_BIN" - "$TARGET_DIR" <<'PY'
import re
import sys
from pathlib import Path

target = Path(sys.argv[1]).resolve()
pattern = re.compile(r"^(?:latino-market-club-agent-trader|lmc-agent-trader)-v(\d+(?:\.\d+){2,})$")
candidates = []
for item in target.parent.iterdir():
    if not item.is_dir() or item.resolve() == target:
        continue
    match = pattern.match(item.name)
    if match:
        version = tuple(int(part) for part in match.group(1).split("."))
        candidates.append((version, item))
if candidates:
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    print(candidates[0][1])
PY
}

if [[ -z "$SOURCE_DIR" ]]; then
  SOURCE_DIR="$(find_previous_install)"
fi

if [[ -z "$SOURCE_DIR" || ! -d "$SOURCE_DIR" ]]; then
  echo "Previous app folder not found. Starting with v${CURRENT_VERSION} recommended defaults."
  exit 0
fi

SOURCE_DIR="$(cd "$SOURCE_DIR" && pwd)"
if [[ "$SOURCE_DIR" == "$TARGET_DIR" ]]; then
  echo "Migration skipped: source and target are the same folder."
  exit 0
fi

echo "Migrating private settings and research data from: $SOURCE_DIR"
mkdir -p data/tokens data/logs data/snapshots data/profiles
chmod 700 data/tokens

# Merge environment files without printing or overwriting private current values.
# v1.8.12.2 recovers missing Schwab credentials independently from the newest
# previous app folder. This prevents a partially migrated release from becoming
# the only source checked by the next installer.
"$PYTHON_BIN" - "$TARGET_DIR" "$SOURCE_DIR" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

target_dir = Path(sys.argv[1]).resolve()
source_dir = Path(sys.argv[2]).resolve()
target_path = target_dir / ".env"
example_path = target_dir / ".env.example"
pattern = re.compile(r"^(?:latino-market-club-agent-trader|lmc-agent-trader)-v(\d+(?:\.\d+){2,})$")


def parse(path: Path) -> tuple[list[str], dict[str, str]]:
    lines = path.read_text().splitlines() if path.exists() else []
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value
    return lines, values


def previous_installs() -> list[Path]:
    candidates: list[tuple[tuple[int, ...], Path]] = []
    for item in target_dir.parent.iterdir():
        if not item.is_dir() or item.resolve() == target_dir:
            continue
        match = pattern.match(item.name)
        if not match:
            continue
        version = tuple(int(part) for part in match.group(1).split("."))
        candidates.append((version, item.resolve()))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    ordered = [path for _, path in candidates]
    if source_dir in ordered:
        ordered.remove(source_dir)
    return [source_dir] + ordered


sources = previous_installs()
source_envs = [folder / ".env" for folder in sources if (folder / ".env").exists()]

if target_path.exists():
    lines, current = parse(target_path)
elif source_envs:
    lines, current = parse(source_envs[0])
elif example_path.exists():
    lines, current = parse(example_path)
else:
    lines, current = [], {}

# Fill blanks from every prior Agent Trader install, newest first.
for env_path in source_envs:
    _, previous = parse(env_path)
    for key, value in previous.items():
        if (key not in current or not current[key].strip()) and value.strip():
            current[key] = value

# Fill any remaining defaults from the packaged example.
_, example = parse(example_path)
for key, value in example.items():
    if key not in current or not current[key].strip():
        current[key] = value

# Realtime Agent Trader must use Schwab market data whenever valid Schwab
# credentials are present. A packaged/default BROKER_PROVIDER=mock must never
# override recovered private Schwab credentials during an upgrade.
if current.get("SCHWAB_APP_KEY", "").strip() and current.get("SCHWAB_APP_SECRET", "").strip():
    current["BROKER_PROVIDER"] = "schwab"

# Safety boundary cannot be inherited away. Schwab is data-only here; execution
# remains simulated and live broker orders remain locked.
current["TRADING_MODE"] = "SIMULATED"
current["ENABLE_LIVE_TRADING"] = "false"
current["LIVE_UNLOCK_PHRASE"] = ""

seen: set[str] = set()
output: list[str] = []
for line in lines:
    if "=" not in line or line.lstrip().startswith("#"):
        output.append(line)
        continue
    key = line.split("=", 1)[0].strip()
    if key in current:
        output.append(f"{key}={current[key]}")
        seen.add(key)
    else:
        output.append(line)
for key, value in current.items():
    if key not in seen:
        output.append(f"{key}={value}")

target_path.write_text("\n".join(output).rstrip() + "\n")
os.chmod(target_path, 0o600)
PY

echo "Environment migrated safely; SIMULATED mode and live lock were enforced."

if [[ ! -f data/runtime/remote_access.json && -f "$SOURCE_DIR/data/runtime/remote_access.json" ]]; then
  mkdir -p data/runtime
  cp "$SOURCE_DIR/data/runtime/remote_access.json" data/runtime/remote_access.json
  chmod 600 data/runtime/remote_access.json
  echo "Remote-access URL metadata migrated."
fi

# Search all previous Agent Trader installs for the newest available token.
if [[ ! -f data/tokens/schwab_token.json ]]; then
  "$PYTHON_BIN" - "$TARGET_DIR" "$SOURCE_DIR" <<'PY'
import re
import shutil
import sys
from pathlib import Path

target_dir = Path(sys.argv[1]).resolve()
source_dir = Path(sys.argv[2]).resolve()
pattern = re.compile(r"^(?:latino-market-club-agent-trader|lmc-agent-trader)-v(\d+(?:\.\d+){2,})$")
candidates = []
for item in target_dir.parent.iterdir():
    if not item.is_dir() or item.resolve() == target_dir:
        continue
    match = pattern.match(item.name)
    if match:
        version = tuple(int(part) for part in match.group(1).split("."))
        candidates.append((version, item.resolve()))
candidates.sort(key=lambda pair: pair[0], reverse=True)
ordered = [path for _, path in candidates]
if source_dir in ordered:
    ordered.remove(source_dir)
ordered.insert(0, source_dir)

target = target_dir / "data" / "tokens" / "schwab_token.json"
for folder in ordered:
    candidate = folder / "data" / "tokens" / "schwab_token.json"
    if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 20:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(candidate, target)
        target.chmod(0o600)
        print(f"Schwab OAuth token migrated from {folder.name}.")
        break
PY
fi

# Recover the richest cumulative SQLite journal, not merely the immediately
# previous version folder. A downloaded-but-never-run build can have no journal,
# and a partially initialized build can contain only a few fresh snapshots. In
# both cases trusting only SOURCE_DIR silently loses the historical Review Center
# data even though older installations still contain it.
"$PYTHON_BIN" - "$TARGET_DIR" "$SOURCE_DIR" <<'PY'
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

target_dir = Path(sys.argv[1]).resolve()
source_dir = Path(sys.argv[2]).resolve()
pattern = re.compile(r"^(?:latino-market-club-agent-trader|lmc-agent-trader)-v(\d+(?:\.\d+){2,})$")


def scalar(connection, sql: str):
    try:
        row = connection.execute(sql).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def metrics(db_path: Path) -> dict[str, object] | None:
    try:
        with sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True) as connection:
            sessions = scalar(connection, """
                SELECT COUNT(*) FROM (
                    SELECT trading_date_et AS day_value FROM paper_trades WHERE trading_date_et IS NOT NULL AND trading_date_et <> ''
                    UNION SELECT trading_date_et FROM shadow_trades WHERE trading_date_et IS NOT NULL AND trading_date_et <> ''
                    UNION SELECT trading_date_et FROM opportunity_records WHERE trading_date_et IS NOT NULL AND trading_date_et <> ''
                )
            """) or 0
            managed = scalar(connection, "SELECT COUNT(*) FROM paper_trades") or 0
            shadow = scalar(connection, "SELECT COUNT(*) FROM shadow_trades") or 0
            opportunities = scalar(connection, "SELECT COUNT(*) FROM opportunity_records") or 0
            snapshots = scalar(connection, "SELECT COUNT(*) FROM market_snapshots") or 0
            latest = scalar(connection, """
                SELECT MAX(day_value) FROM (
                    SELECT trading_date_et AS day_value FROM paper_trades
                    UNION ALL SELECT trading_date_et FROM shadow_trades
                    UNION ALL SELECT trading_date_et FROM opportunity_records
                )
            """) or ""
    except (sqlite3.Error, OSError):
        return None
    return {
        "sessions": int(sessions),
        "managed": int(managed),
        "shadow": int(shadow),
        "opportunities": int(opportunities),
        "snapshots": int(snapshots),
        "latest": str(latest),
    }


def score(item: tuple[tuple[int, ...], Path, dict[str, object]]):
    version, _path, m = item
    # Distinct trading sessions are the strongest evidence that a journal is a
    # cumulative historical copy. Latest trading date breaks ties before row
    # volume so one noisy partial day cannot beat a multi-session journal.
    return (
        int(m["sessions"]),
        str(m["latest"]),
        int(m["managed"]) + int(m["shadow"]),
        int(m["opportunities"]),
        int(m["snapshots"]),
        version,
    )

candidates = []
for item in target_dir.parent.iterdir():
    if not item.is_dir() or item.resolve() == target_dir:
        continue
    match = pattern.match(item.name)
    if not match:
        continue
    db_path = item / "data" / "lmc_agent_trader.db"
    if not db_path.exists() or db_path.stat().st_size <= 0:
        continue
    m = metrics(db_path)
    if m is None:
        continue
    version = tuple(int(part) for part in match.group(1).split("."))
    candidates.append((version, item.resolve(), m))

target_db = target_dir / "data" / "lmc_agent_trader.db"
target_metrics = metrics(target_db) if target_db.exists() else None

if candidates:
    best_version, best_folder, best_metrics = max(candidates, key=score)
    source_db = best_folder / "data" / "lmc_agent_trader.db"
    target_db.parent.mkdir(parents=True, exist_ok=True)
    if target_metrics is not None and score(((0,), target_dir, target_metrics)) >= score((best_version, best_folder, best_metrics)):
        print("Existing research database is already at least as complete as the richest prior journal.")
        raise SystemExit(0)
    if target_db.exists():
        backup = target_db.with_name(target_db.stem + ".pre_repair_backup" + target_db.suffix)
        if not backup.exists():
            shutil.copy2(target_db, backup)
        target_db.unlink()
    compactor = target_dir / "scripts" / "compact_research_db.py"
    if compactor.exists() and (target_dir / "src" / "lmc_agent_trader").exists():
        subprocess.run(
            [sys.executable, str(compactor), "--source", str(source_db), "--target", str(target_db)],
            cwd=target_dir,
            check=True,
        )
    else:
        # Minimal migration fixtures and legacy source-only installs may not
        # contain the v1.8.12.8 compactor. Preserve the established fallback.
        with sqlite3.connect(f"file:{source_db}?mode=ro", uri=True) as src, sqlite3.connect(target_db) as dst:
            src.backup(dst)
    repaired = metrics(target_db)
    if repaired is None:
        raise RuntimeError("Recovered database could not be opened for verification.")
    required = ("sessions", "managed", "shadow", "opportunities", "snapshots")
    mismatches = {
        key: (best_metrics[key], repaired[key])
        for key in required
        if int(repaired[key]) != int(best_metrics[key])
    }
    if mismatches:
        raise RuntimeError(f"Historical recovery verification failed: {mismatches}")
    print(
        "VERIFIED historical recovery from "
        f"{best_folder.name} · {repaired['sessions']} sessions, "
        f"{repaired['managed']} managed, {repaired['shadow']} shadow, "
        f"{repaired['opportunities']} opportunities, {repaired['snapshots']} snapshots."
    )
else:
    print("No prior Agent Trader research database was available to migrate.")
PY

# Preserve the current manual emergency state. Earlier releases already
# cleared legacy automatic latches during their own migration. v1.8.5 must
# not silently re-enable an engine that the user intentionally stopped.
if [[ -f data/lmc_agent_trader.db ]]; then
  echo "Kill-switch state preserved from the previous version."
fi

MARKER="data/.migration_v${CURRENT_VERSION}_complete"
if [[ ! -f "$MARKER" ]]; then
  "$PYTHON_BIN" - "$SOURCE_DIR" <<'PY'
import json
import sys
from pathlib import Path

source = Path(sys.argv[1])
target = Path.cwd()


def merge(base, override):
    if isinstance(base, dict) and isinstance(override, dict):
        result = dict(base)
        for key, value in override.items():
            result[key] = merge(result[key], value) if key in result else value
        return result
    return override

for name in ("risk", "simulation", "options", "strategy", "gex", "data", "realtime"):
    old_path = source / "config" / f"{name}.json"
    new_path = target / "config" / f"{name}.json"
    if not old_path.exists() or not new_path.exists():
        continue
    try:
        base = json.loads(new_path.read_text())
        old = json.loads(old_path.read_text())
        merged = merge(base, old)
        if name == "simulation":
            merged.setdefault("trend_follow_entry_enabled", True)
            merged.setdefault("trend_follow_min_aligned_timeframes", 2)
            merged.setdefault("entry_library_enabled", True)
            merged.setdefault("defense_engine_enabled", True)
            merged.setdefault("defense_exit_enabled", True)
            # v1.8.5 quality-first testing policy: preserve strategy/risk preferences while
            # enforcing the newly approved managed/shadow research structure.
            merged["managed_daily_trade_limit"] = 25
            merged["normal_daily_trade_limit"] = 25
            merged["extended_daily_trade_limit"] = 25
            merged["extended_trading_requires_positive_daily_pnl"] = False
            merged["extended_trading_requires_strong_setup"] = False
            merged["minimum_minutes_between_trades"] = 5
            merged["same_setup_reentry_requires_reset"] = True
            merged["require_tactical_entry_trigger"] = True
            merged["anti_chase_enabled"] = True
            # v1.8.5: 2m is primary execution authority; 1m only confirms exhaustion.
            merged["anti_chase_rsi_threshold"] = 72.0
            merged["anti_chase_1m_confirmation_rsi_threshold"] = 70.0
            merged["anti_chase_min_pullback_atr"] = 0.20
            merged["anti_chase_trend_reset_2m_rsi_threshold"] = 80.0
            merged["anti_chase_trend_reset_1m_rsi_threshold"] = 75.0
            merged["anti_chase_trend_reset_extension_atr"] = 1.0
            # v1.8.8: durable exhaustion/location defense and cross-setup re-entry reset.
            merged["anti_chase_5m_extreme_rsi_threshold"] = 25.0
            merged["anti_chase_15m_extreme_rsi_threshold"] = 20.0
            merged["same_direction_reentry_requires_reset"] = True
            merged["same_setup_reentry_requires_reset"] = True
            merged["anti_chase_day_extreme_buffer_atr"] = 0.25
            merged["anti_chase_day_extreme_min_extension_atr"] = 0.05
            merged["data_defense_grace_seconds"] = 8.0
            merged["data_defense_bad_observations_required"] = 3
            merged["data_defense_recovery_observations_required"] = 2
            merged["data_defense_tighten_once"] = True
            merged["fast_profit_protection_enabled"] = True
            merged.setdefault("fast_profit_trigger_r", 0.50)
            merged.setdefault("fast_profit_window_seconds", 90)
            merged.setdefault("fast_profit_lock_r", 0.0)
            # v1.8.12: historical managed-trade review showed excessive giveback
            # after +1R. Preserve the fast +0.5R breakeven rule, then enforce
            # the newly approved ~0.5R maximum giveback ladder.
            merged["profit_lock_enabled"] = True
            merged["profit_lock_ladder"] = [
                {"trigger_r": 1.0, "lock": "lock_r", "lock_r": 0.5},
                {"trigger_r": 1.5, "lock": "lock_r", "lock_r": 1.0},
                {"trigger_r": 2.0, "lock": "lock_r", "lock_r": 1.5},
                {"trigger_r": 2.5, "lock": "lock_r", "lock_r": 2.0},
                {"trigger_r": 3.0, "lock": "lock_r", "lock_r": 2.5},
            ]
            merged["post_exit_quote_capture_enabled"] = True
            merged["post_exit_quote_horizons_minutes"] = [5, 10, 15]
            merged["shadow_execution_enabled"] = True
            merged.setdefault("shadow_contracts_per_trade", merged.get("contracts_per_trade", 2))
            merged.setdefault("shadow_max_hold_minutes", 45)
            merged["shadow_daily_trade_limit"] = None
        if name == "risk":
            merged["max_trades_per_day"] = 25
            # v1.8.5 intentionally resets the approved default guardrail even
            # if the previous paper-testing profile had been raised (for example 20).
            # The user-facing toggle is still preserved and can disable the stop.
            merged["max_consecutive_losses"] = 3
            merged.setdefault("consecutive_loss_shutdown_enabled", True)
            merged["consecutive_loss_scope"] = "DAILY"
            merged["green_day_protection_enabled"] = True
            merged["green_day_activation_pnl_dollars"] = 300.0
            merged["green_day_activation_single_trade_r"] = 3.0
            merged["green_day_max_losses_since_peak"] = 3
            merged["green_day_min_peak_pnl_for_giveback"] = 300.0
            merged["green_day_max_peak_giveback_fraction"] = 0.30
        if name == "gex":
            merged["hard_filter_enabled"] = False
        if name == "strategy":
            merged["session_context_entry_floor"] = 5.0
            merged["higher_timeframe_countertrend_floor"] = -45.0
            merged["higher_timeframe_override_session_score"] = 25.0
            merged["higher_timeframe_override_execution_score"] = 25.0
            merged["failed_retest_min_session_score"] = 15.0
            merged["failed_retest_continuation_buffer_atr"] = 0.05
            merged["level_rejection_min_session_score"] = 15.0
            merged["level_rejection_min_move_away_atr"] = 0.12
            merged["level_rejection_allowed_timeframes"] = ["DAILY", "WEEKLY", "MONTHLY"]
            # v1.8.12: one-sided capitulation reversal authority validated on
            # QQQ history. Overbought->PUT symmetry is intentionally absent.
            merged["extreme_bullish_reversal_enabled"] = True
            merged["extreme_reversal_15m_rsi_max"] = 30.0
            merged["extreme_reversal_15m_close_z_max"] = -3.0
            merged["extreme_reversal_15m_wick_z_max"] = -3.5
            merged["extreme_reversal_15m_rvol_min"] = 1.5
            merged["extreme_reversal_1h_rsi_max"] = 40.0
            merged["extreme_reversal_min_rebound_atr"] = 0.50
            merged["extreme_reversal_authority_score"] = 85.0
            flags = merged.setdefault("entry_setups", {})
            for setup_name in (
                "EMA_PULLBACK", "VWAP_RECLAIM", "BREAKOUT_RETEST",
                "FAILED_RETEST_CONTINUATION", "OPENING_RANGE_RETEST",
                "SQUEEZE_RELEASE", "LEVEL_REJECTION", "EXTREME_BULLISH_REVERSAL",
            ):
                flags.setdefault(setup_name, True)
            flags["EXTREME_BULLISH_REVERSAL"] = True
        new_path.write_text(json.dumps(merged, indent=2) + "\n")
    except Exception as exc:
        print(f"Could not merge {name}.json: {exc}; using v1.8.12.10 defaults")
PY

  if [[ -d "$SOURCE_DIR/data/profiles" ]]; then
    cp -R "$SOURCE_DIR/data/profiles/." data/profiles/ 2>/dev/null || true
  fi
  printf 'source=%s\ncompleted_at=%s\n' "$SOURCE_DIR" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$MARKER"
  echo "Configuration profiles merged with v1.8.12 approved profit-lock and extreme-reversal defaults."
else
  echo "Configuration migration already completed; current v1.8.12.10 settings were preserved."
fi

echo "Migration complete. The previous folder was not changed."
