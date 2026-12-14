#!/bin/bash
set -eu
RADAR_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$RADAR_ROOT"
export PYTHONDONTWRITEBYTECODE=1
if [ -x "$RADAR_ROOT/.venv/bin/python" ]; then
  RADAR_PYTHON="$RADAR_ROOT/.venv/bin/python"
else
  RADAR_PYTHON="${RADAR_PYTHON:-python3}"
fi
exec "$RADAR_PYTHON" -m radar run --kind "${1:-daily}"
