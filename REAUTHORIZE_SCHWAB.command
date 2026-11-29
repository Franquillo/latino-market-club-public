#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"
STATUS=0
ENGINE_WAS_RUNNING=0
ENGINE_PID=""
PID_FILE="data/runtime/realtime_engine.pid"
LOG_FILE="data/logs/realtime_engine.log"

is_realtime_engine_pid() {
  local pid="$1"
  [[ -n "$pid" ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  local command_line
  command_line="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  [[ "$command_line" == *"run_realtime_engine.py"* ]]
}

pause_realtime_engine() {
  if [[ ! -f "$PID_FILE" ]]; then
    return 0
  fi
  ENGINE_PID="$(tr -dc '0-9' < "$PID_FILE" 2>/dev/null || true)"
  if ! is_realtime_engine_pid "$ENGINE_PID"; then
    rm -f "$PID_FILE"
    ENGINE_PID=""
    return 0
  fi

  ENGINE_WAS_RUNNING=1
  echo "Pausing the realtime engine safely before Schwab OAuth..."
  kill -TERM "$ENGINE_PID" 2>/dev/null || true
  for _ in {1..100}; do
    if ! is_realtime_engine_pid "$ENGINE_PID"; then
      rm -f "$PID_FILE"
      echo "Realtime engine paused."
      return 0
    fi
    sleep 0.1
  done
  echo "ERROR: Realtime engine did not stop within 10 seconds."
  echo "Authorization was NOT started. Use Control+C in the main Agent Trader Terminal and retry."
  return 1
}

restart_realtime_engine() {
  if [[ "$ENGINE_WAS_RUNNING" -ne 1 ]]; then
    return 0
  fi
  echo
  echo "Restarting the realtime engine..."
  mkdir -p data/runtime data/logs
  nohup .venv/bin/python scripts/run_realtime_engine.py >> "$LOG_FILE" 2>&1 </dev/null &
  local new_pid=$!
  for _ in {1..50}; do
    sleep 0.1
    if [[ -f "$PID_FILE" ]]; then
      local recorded
      recorded="$(tr -dc '0-9' < "$PID_FILE" 2>/dev/null || true)"
      if is_realtime_engine_pid "$recorded"; then
        echo "Realtime engine restarted successfully (PID $recorded)."
        return 0
      fi
    fi
    if ! kill -0 "$new_pid" 2>/dev/null; then
      break
    fi
  done
  echo "WARNING: Schwab authorization succeeded, but the realtime engine did not restart cleanly."
  echo "Use START_AGENT_TRADER.command before the next market session and review data/logs/realtime_engine.log."
  return 1
}

if [[ ! -d .venv ]]; then
  echo "Missing .venv. Run SETUP_AND_START.command first."
  STATUS=1
else
  source .venv/bin/activate
  if ! pause_realtime_engine; then
    STATUS=1
  else
    echo
    python scripts/connect_schwab.py --force
    STATUS=$?
    if [[ "$STATUS" -eq 0 ]]; then
      echo
      python scripts/check_schwab_auth.py || true
    fi
    if ! restart_realtime_engine; then
      [[ "$STATUS" -eq 0 ]] && STATUS=3
    fi
  fi
fi

echo
if [[ "$STATUS" -eq 0 ]]; then
  echo "DONE: Schwab authorization is healthy and Agent Trader is ready."
else
  echo "Schwab re-authorization workflow finished with status $STATUS."
fi
printf '\nPress any key to close this window...'
read -r -n 1 _ || true
exit "$STATUS"
