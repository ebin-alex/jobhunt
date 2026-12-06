#!/usr/bin/env bash
# Wrapper so you can run `jobhunt ...` from anywhere without activating anything.
cd "$(dirname "$(readlink -f "$0")")" || exit 1

# Prefer the project venv (needed for --render / Playwright), fall back to system python.
if [ -x ".venv/bin/python" ]; then
    PY=".venv/bin/python"
else
    PY="python3"
fi

exec "$PY" -m jobhunt "$@"
