#!/bin/bash
# Runs the agent once and appends everything it prints (including errors) to logs/scheduled.log.
# Used by the weekday schedule on macOS (launchd) and Linux (cron).
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs
if [ -x ".venv/bin/python" ]; then PY=".venv/bin/python"; else PY="python3"; fi
{
  echo "=== $(date) ==="
  "$PY" -m src.main run
  code=$?
  if [ $code -ne 0 ]; then echo "ERROR: run failed with exit code $code (see logs/agent.log)"; fi
} >> logs/scheduled.log 2>&1
