#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Missing python3 (3.12+ required)." >&2
  exit 1
fi

"$PYTHON_BIN" "$ROOT/server/portable_launcher.py" --no-browser &
SERVER_PID=$!

cleanup() {
  if kill -0 "$SERVER_PID" >/dev/null 2>&1; then
    kill "$SERVER_PID" >/dev/null 2>&1 || true
    wait "$SERVER_PID" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

READY_FILE="$ROOT/runtime/state/ready.json"
for _ in $(seq 1 60); do
  if ! kill -0 "$SERVER_PID" >/dev/null 2>&1; then
    wait "$SERVER_PID" || exit $?
    break
  fi
  if [ -f "$READY_FILE" ]; then
    break
  fi
  sleep 0.5
done

if [ -f "$READY_FILE" ]; then
  eval "$("$PYTHON_BIN" -c '
import json, sys
d = json.load(open(sys.argv[1]))
print(f"export BB_ORIGIN=\"{d[\"url\"]}\"")
print(f"export BB_LOGIN_HOST=\"127.0.0.1\"")
print(f"export BB_LOGIN_PORT=\"{d[\"native_port\"]}\"")
' "$READY_FILE")"
  echo "Godot client env -> BB_ORIGIN=$BB_ORIGIN BB_LOGIN_PORT=$BB_LOGIN_PORT"
fi

GODOT_BIN="${GODOT_BIN:-}"
if [ -z "$GODOT_BIN" ]; then
  if [ -x "/Applications/Godot.app/Contents/MacOS/Godot" ]; then
    GODOT_BIN="/Applications/Godot.app/Contents/MacOS/Godot"
  elif command -v godot >/dev/null 2>&1; then
    GODOT_BIN="$(command -v godot)"
  fi
fi

if [ -n "$GODOT_BIN" ]; then
  "$GODOT_BIN" --path "$ROOT/client_godot" &
  GODOT_PID=$!
  wait "$GODOT_PID" || true
else
  echo "Godot binary not found; server running. Open client_godot/project.godot in Godot and press Cmd+B."
  wait "$SERVER_PID"
fi
