#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
bash scripts/check_tailscale_access.sh
printf '\nPress any key to close this window...'
read -r -n 1 _ || true
