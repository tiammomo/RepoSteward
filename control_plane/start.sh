#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${REPOSTEWARD_PORT:-8787}"
HOST="${REPOSTEWARD_HOST:-127.0.0.1}"

PYTHON_BIN="${REPOSTEWARD_PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  if [ -x "$ROOT_DIR/.venv/bin/python" ]; then
    PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
  elif [ -x "$ROOT_DIR/../.venv/bin/python" ]; then
    PYTHON_BIN="$ROOT_DIR/../.venv/bin/python"
  elif [ -x "$ROOT_DIR/../teach-reposteward/.venv/bin/python" ]; then
    PYTHON_BIN="$ROOT_DIR/../teach-reposteward/.venv/bin/python"
  else
    PYTHON_BIN="python3"
  fi
fi

export PYTHONPATH="$ROOT_DIR/backend:${PYTHONPATH:-}"
echo "RepoSteward · Coding Agent 生产控制面启动中 -> http://${HOST}:${PORT}"
exec "$PYTHON_BIN" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
