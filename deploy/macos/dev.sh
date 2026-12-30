#!/usr/bin/env bash
# One entrypoint for the macOS hybrid development environment.
set -euo pipefail
MACOS_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$MACOS_DIR/../.." && pwd)"
PYTHON_BIN="${COA_MACOS_PYTHON:-$REPO_DIR/.venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then PYTHON_BIN=python3; fi
exec "$PYTHON_BIN" "$MACOS_DIR/scripts/manage.py" "$@"
