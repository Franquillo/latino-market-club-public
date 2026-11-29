#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/tailscale_common.sh
if ! TS_CLI="$(find_tailscale_cli)"; then
  echo "Tailscale CLI not found. Nothing was changed."
  exit 2
fi
"$TS_CLI" serve reset || true
rm -f data/runtime/remote_access.json
echo "Agent Trader remote access disabled. Tailscale remains installed and connected."
