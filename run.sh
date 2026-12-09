#!/usr/bin/env bash
# Start Baymax: creates a venv on first run, then serves http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-$(command -v python3.12 || command -v python3.13 || command -v python3.11 || command -v python3)}"
if [ ! -d .venv ]; then
  echo "Creating virtualenv with $PY"
  "$PY" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi
cd backend
exec ../.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port "${PORT:-8000}" "$@"
