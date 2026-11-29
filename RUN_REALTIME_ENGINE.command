#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -d .venv ]]; then
  echo "Missing .venv. Run SETUP_AND_START.command first."
  read -r -p "Press Return to close..."
  exit 1
fi
source .venv/bin/activate
python scripts/run_realtime_engine.py
