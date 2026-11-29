#!/usr/bin/env bash
set -euo pipefail

find_tailscale_cli() {
  if command -v tailscale >/dev/null 2>&1; then
    command -v tailscale
    return 0
  fi
  for candidate in \
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale" \
    "/Applications/Tailscale.app/Contents/MacOS/tailscale" \
    "/Applications/Tailscale.app/Contents/Macos/Tailscale" \
    "/Applications/Tailscale.app/Contents/Macos/tailscale" \
    "/usr/local/bin/tailscale" \
    "/opt/homebrew/bin/tailscale"; do
    if [[ -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

remote_metadata_path() {
  printf '%s/data/runtime/remote_access.json\n' "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
}

write_remote_metadata() {
  local ts_cli="$1"
  local project_root status_file
  project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  mkdir -p "$project_root/data/runtime"
  status_file="$(mktemp)"
  "$ts_cli" status --json > "$status_file"
  python3 - "$status_file" "$project_root/data/runtime/remote_access.json" <<'PYJSON'
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

status_path = Path(sys.argv[1])
output = Path(sys.argv[2])
try:
    status = json.loads(status_path.read_text())
except Exception:
    status = {}
self_info = status.get("Self") or {}
dns = str(self_info.get("DNSName") or "").rstrip(".")
ips = self_info.get("TailscaleIPs") or []
ipv4 = next((str(value) for value in ips if ":" not in str(value)), "")
if dns:
    mobile = f"https://{dns}"
    desktop = f"https://{dns}:8501"
elif ipv4:
    mobile = f"https://{ipv4}"
    desktop = f"https://{ipv4}:8501"
else:
    mobile = ""
    desktop = ""
payload = {
    "enabled": bool(mobile),
    "hostname": dns,
    "tailscale_ipv4": ipv4,
    "mobile_url": mobile,
    "cockpit_url": mobile,
    "dashboard_url": desktop,
    "configured_at": datetime.now(timezone.utc).isoformat(),
    "access_scope": "TAILNET_ONLY",
    "primary_service": "LMC_REMOTE_CONSOLE",
}
output.write_text(json.dumps(payload, indent=2) + "\n")
PYJSON
  chmod 600 "$project_root/data/runtime/remote_access.json" 2>/dev/null || true
  rm -f "$status_file"
}
