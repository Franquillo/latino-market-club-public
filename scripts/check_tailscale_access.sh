#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/tailscale_common.sh

if ! TS_CLI="$(find_tailscale_cli)"; then
  echo "Tailscale CLI not found."
  exit 2
fi

echo "Tailscale device status:"
"$TS_CLI" status || true
echo
echo "Serve status:"
"$TS_CLI" serve status || true
write_remote_metadata "$TS_CLI" || true

echo
echo "Local app checks:"
if curl -fsS --max-time 3 http://127.0.0.1:8765/healthz >/dev/null 2>&1; then echo "  Unified Remote Console: OK"; else echo "  Unified Remote Console: NOT RUNNING"; fi
if curl -fsS --max-time 3 http://127.0.0.1:8501/_stcore/health >/dev/null 2>&1; then echo "  Desktop Streamlit dashboard: OK"; else echo "  Desktop Streamlit dashboard: NOT RUNNING"; fi

python3 - <<'PY'
import json
from pathlib import Path
p = Path('data/runtime/remote_access.json')
try:
    d = json.loads(p.read_text())
except Exception:
    d = {}
print("\nRemote URLs:")
print("  Main mobile console:", d.get('mobile_url') or 'Unavailable')
print("  Optional desktop dashboard:", d.get('dashboard_url') or 'Unavailable')
PY
