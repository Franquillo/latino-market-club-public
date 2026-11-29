#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -d .venv ]]; then
  echo "Missing .venv. Run SETUP_AND_START.command first."
else
  source .venv/bin/activate
  python scripts/check_schwab_auth.py || true
fi
printf '\nPress any key to close this window...'
read -r -n 1 _ || true
