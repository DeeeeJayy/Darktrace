#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"

if [[ -x "$BACKEND_DIR/.venv/bin/python" ]]; then
    PYTHON="$BACKEND_DIR/.venv/bin/python"
else
    VENV_DIR="${DARKTRACE_VENV_DIR:-$HOME/.venvs/darktrace}"
    PYTHON="$VENV_DIR/bin/python"
fi

if [[ ! -x "$PYTHON" ]]; then
    echo "Project Python environment not found. Run ./run_project.sh first to install dependencies." >&2
    exit 1
fi

cd "$BACKEND_DIR"
exec "$PYTHON" reset_sysadmin_password.py
