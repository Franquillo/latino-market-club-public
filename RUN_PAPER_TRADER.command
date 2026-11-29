#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "RUN_PAPER_TRADER.command is the legacy 30-60 second polling engine."
echo "Use START_AGENT_TRADER.command for the event-driven real-time engine."
read -r -p "Run the legacy engine anyway? Type YES: " answer
[[ "$answer" == "YES" ]] || exit 0
if [[ ! -d .venv ]]; then
  echo "Missing .venv. Run SETUP_AND_START.command first."
  read -r -p "Press Return to close..."
  exit 1
fi
source .venv/bin/activate
python scripts/run_paper_trader.py
