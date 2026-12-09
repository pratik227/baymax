#!/usr/bin/env bash
# Start Baymax: creates a Python 3.12+ venv on first run, then serves http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")"

is_312_plus() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; }

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.12 python3.13 python3.14 python3; do
    if command -v "$c" >/dev/null && is_312_plus "$(command -v "$c")"; then PY="$(command -v "$c")"; break; fi
  done
fi
if [ -z "$PY" ] || ! is_312_plus "$PY"; then
  echo "Baymax needs Python 3.12 or newer. Install it with:  brew install python@3.12" >&2
  exit 1
fi

# Rebuild the venv if it was made with an older Python.
if [ -d .venv ] && ! is_312_plus .venv/bin/python; then
  echo "Existing .venv uses an older Python; recreating it with $PY"
  rm -rf .venv
fi
if [ ! -d .venv ]; then
  echo "Creating virtualenv with $PY ($("$PY" --version))"
  "$PY" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
fi
# Keep dependencies in step with requirements.txt (fast no-op when already satisfied).
.venv/bin/pip install -q -r requirements.txt

cd backend
exec ../.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port "${PORT:-8000}" "$@"
