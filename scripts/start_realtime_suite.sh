#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -d .venv ]]; then
  echo "Missing .venv. Run SETUP_AND_START.command first."
  exit 1
fi
source .venv/bin/activate
mkdir -p data/runtime data/logs

echo "Checking Schwab authorization and live QQQ access..."
AUTH_STATUS=0
python scripts/check_schwab_auth.py --startup || AUTH_STATUS=$?
if [[ "$AUTH_STATUS" -eq 2 || "$AUTH_STATUS" -eq 4 ]]; then
  echo
  echo "Schwab re-authorization is required before the realtime engine can start."
  echo "Opening the explicit browser-assisted OAuth flow now..."
  python scripts/connect_schwab.py --force
  echo
  python scripts/check_schwab_auth.py --startup
elif [[ "$AUTH_STATUS" -ne 0 ]]; then
  echo
  echo "ERROR: Schwab market data could not be validated."
  echo "The realtime engine will NOT start."
  echo "The OAuth token was not replaced because this failure was not proven to be an authorization failure."
  exit "$AUTH_STATUS"
fi
echo

# Never silently fall back to deterministic MockBroker in the normal realtime
# launcher. --mock remains available only when explicitly requested by a
# developer/test command.
PROVIDER="$(python - <<'PYPROVIDER'
from lmc_agent_trader.settings import Settings
print(Settings.from_env().broker_provider)
PYPROVIDER
)"
if [[ "$PROVIDER" != "schwab" ]]; then
  echo "ERROR: BROKER_PROVIDER is '$PROVIDER', not 'schwab'."
  echo "The realtime Agent Trader will NOT start on mock market data."
  echo "Re-run SETUP_AND_START.command so private Schwab settings are repaired."
  exit 5
fi

is_realtime_engine_pid() {
  local pid="$1"
  [[ -n "$pid" ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  local command_line
  command_line="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  [[ "$command_line" == *"run_realtime_engine.py"* ]]
}

cleanup() {
  if [[ -f data/runtime/realtime_engine.pid ]]; then
    RUNTIME_ENGINE_PID="$(tr -dc '0-9' < data/runtime/realtime_engine.pid 2>/dev/null || true)"
    is_realtime_engine_pid "$RUNTIME_ENGINE_PID" && kill "$RUNTIME_ENGINE_PID" 2>/dev/null || true
  elif [[ -n "${ENGINE_PID:-}" ]] && is_realtime_engine_pid "$ENGINE_PID"; then
    kill "$ENGINE_PID" 2>/dev/null || true
  fi
  [[ -n "${CONSOLE_PID:-}" ]] && kill "$CONSOLE_PID" 2>/dev/null || true
  wait "${ENGINE_PID:-}" "${CONSOLE_PID:-}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

python scripts/run_realtime_engine.py >> data/logs/realtime_engine.log 2>&1 &
ENGINE_PID=$!
python scripts/run_live_cockpit.py >> data/logs/remote_console.log 2>&1 &
CONSOLE_PID=$!

sleep 2
if ! kill -0 "$ENGINE_PID" 2>/dev/null; then
  echo "WARNING: Real-time engine did not stay running."
  echo "The desktop dashboard will still open so Schwab OAuth/settings can be fixed."
  echo "See data/logs/realtime_engine.log"
  tail -30 data/logs/realtime_engine.log || true
  ENGINE_PID=""
fi
if ! kill -0 "$CONSOLE_PID" 2>/dev/null; then
  echo "WARNING: Remote Console failed to start. Check data/logs/remote_console.log"
  CONSOLE_PID=""
fi
if command -v open >/dev/null 2>&1; then
  open "http://127.0.0.1:8765" >/dev/null 2>&1 || true
fi

if [[ -f scripts/tailscale_common.sh ]]; then
  source scripts/tailscale_common.sh
  if TS_CLI="$(find_tailscale_cli 2>/dev/null)"; then
    if "$TS_CLI" serve status >/dev/null 2>&1; then
      write_remote_metadata "$TS_CLI" >/dev/null 2>&1 || true
    fi
  fi
fi

echo "Real-time engine PID: ${ENGINE_PID:-not running}"
echo "Remote Console PID: ${CONSOLE_PID:-not running}"
echo "Local unified console: http://127.0.0.1:8765"
echo "Local research/config dashboard: http://127.0.0.1:8501"
if [[ -f data/runtime/remote_access.json ]]; then
  python - <<'PYREMOTE'
import json
from pathlib import Path
try:
    data = json.loads(Path('data/runtime/remote_access.json').read_text())
except Exception:
    data = {}
if data.get('mobile_url'):
    print('iPhone Remote Console:', data['mobile_url'])
if data.get('dashboard_url'):
    print('Optional desktop dashboard:', data['dashboard_url'])
PYREMOTE
else
  echo "iPhone access: not configured. Run ENABLE_IPHONE_ACCESS.command after installing Tailscale."
fi
echo "The browser may be closed. Keep this Terminal, the Mac, and Tailscale running."
echo "Press Control+C in this Terminal to stop the whole suite."
streamlit run app.py --server.address 127.0.0.1 --server.port 8501
