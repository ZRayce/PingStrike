#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN=${PYTHON_BIN:-python3}
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN=${PYTHON_BIN:-python}
else
  echo "python3 or python is required" >&2
  exit 1
fi

HOST=${HOST:-127.0.0.1}
PORT=${PORT:-5050}
DATA_DIR=${DATA_DIR:-data}

"$PYTHON_BIN" server.py --host "$HOST" --port "$PORT" --data-dir "$DATA_DIR" &
SERVER_PID=$!
BOT_ONE_PID=
BOT_TWO_PID=

cleanup() {
  if [ -n "$BOT_ONE_PID" ]; then
    kill "$BOT_ONE_PID" 2>/dev/null || true
  fi
  if [ -n "$BOT_TWO_PID" ]; then
    kill "$BOT_TWO_PID" 2>/dev/null || true
  fi
  kill "$SERVER_PID" 2>/dev/null || true
  wait "$SERVER_PID" 2>/dev/null || true
}

trap cleanup INT TERM EXIT
sleep 1

"$PYTHON_BIN" client.py --host "$HOST" --port "$PORT" --name Alpha --bot --bot-min-ms 160 --bot-max-ms 700 &
BOT_ONE_PID=$!

"$PYTHON_BIN" client.py --host "$HOST" --port "$PORT" --name Bravo --bot --bot-min-ms 220 --bot-max-ms 850 &
BOT_TWO_PID=$!

echo "PingStrike smoke test running on $HOST:$PORT"
echo "Press Ctrl+C to stop. For human play, run client.py in separate terminals."

wait "$SERVER_PID"

