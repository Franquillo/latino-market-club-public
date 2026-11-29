#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/tailscale_common.sh

if ! TS_CLI="$(find_tailscale_cli)"; then
  echo "Tailscale is not installed or its CLI could not be found."
  echo "Install Tailscale on the Mac and iPhone, then run this command again."
  exit 2
fi
if ! "$TS_CLI" status >/dev/null 2>&1; then
  echo "Tailscale is installed but not connected."
  if command -v open >/dev/null 2>&1; then open -a Tailscale >/dev/null 2>&1 || true; fi
  echo "Sign in on this Mac, then run ENABLE_IPHONE_ACCESS.command again."
  exit 3
fi

if ! curl -fsS --max-time 3 http://127.0.0.1:8765/healthz >/dev/null 2>&1; then
  echo "The LMC Remote Console is not running on port 8765."
  echo "Start Agent Trader first with START_AGENT_TRADER.command."
  exit 4
fi

cat <<'TEXT'
Configuring private Tailscale access using the current Serve CLI:
  Main phone URL -> LMC Remote Console (127.0.0.1:8765)
  Optional desktop URL on :8501 -> full Streamlit research/config dashboard

No router ports are opened. Tailscale Funnel is not used.
TEXT

"$TS_CLI" serve reset >/dev/null 2>&1 || true
"$TS_CLI" serve --bg http://127.0.0.1:8765
if curl -fsS --max-time 3 http://127.0.0.1:8501/_stcore/health >/dev/null 2>&1; then
  "$TS_CLI" serve --bg --https=8501 http://127.0.0.1:8501
else
  echo "Streamlit is not running yet, so only the main phone console was configured."
fi
write_remote_metadata "$TS_CLI"

echo
"$TS_CLI" serve status || true
python3 - <<'PY'
import json
from pathlib import Path
p = Path('data/runtime/remote_access.json')
try:
    d = json.loads(p.read_text())
except Exception:
    d = {}
print("\nIPHONE ACCESS ENABLED")
print("Main mobile console:", d.get('mobile_url') or 'Unavailable')
print("Optional desktop dashboard:", d.get('dashboard_url') or 'Unavailable')
print("\nOn the iPhone, keep Tailscale connected and open the main mobile URL in Safari.")
print("Use Share > Add to Home Screen for the app-style layout and notifications.")
PY
