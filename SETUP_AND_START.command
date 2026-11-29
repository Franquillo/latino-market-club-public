#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

# Bootstrap first so the migration runs inside the release virtualenv with
# pandas and every other application dependency available.
bash scripts/bootstrap.sh
source .venv/bin/activate

# Historical recovery is a hard gate. Never start the realtime suite until the
# richest prior research journal has been recovered and verified.
if [[ $# -gt 0 ]]; then
  bash scripts/migrate_from_previous.sh "$1"
fi
bash scripts/start_realtime_suite.sh
