#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON_BIN=""
for candidate in python3.12 python3.11 python3.13 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python 3.11 or 3.12 is required."
  exit 1
fi

PYTHON_VERSION="$($PYTHON_BIN -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
case "$PYTHON_VERSION" in
  3.11|3.12|3.13) ;;
  *)
    echo "Unsupported Python version: $PYTHON_VERSION. Install Python 3.12."
    exit 1
    ;;
esac

echo "Using $PYTHON_BIN ($PYTHON_VERSION)"
"$PYTHON_BIN" -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e .

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi
chmod 600 .env

mkdir -p data/tokens data/logs data/snapshots data/profiles data/runtime
chmod 700 data/tokens

TEST_TEMP_DIR="$PWD/.pytest_tmp"
rm -rf "$TEST_TEMP_DIR"
mkdir -p "$TEST_TEMP_DIR"
cleanup_test_temp() { rm -rf "$TEST_TEMP_DIR"; }
trap cleanup_test_temp EXIT
python -m pytest -q --basetemp="$TEST_TEMP_DIR"
cleanup_test_temp
trap - EXIT

echo
echo "Bootstrap complete and tests passed."
echo "Start real-time suite: bash scripts/start.sh"
echo "One snapshot: python scripts/collect_snapshot.py"
echo "Legacy polling engine (not recommended): python scripts/run_paper_trader.py"
echo "Optional shadow-only collector: python scripts/run_shadow_collector.py"
echo "Optional iPhone access: double-click ENABLE_IPHONE_ACCESS.command after installing Tailscale"
