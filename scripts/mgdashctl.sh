#!/usr/bin/env bash
set -euo pipefail

MAIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="$MAIN_DIR/logs"
PID_FILE="$LOG_DIR/server.pid"
LOG_FILE="$LOG_DIR/server.log"
HOST="127.0.0.1"
PORT="8789"
PY="$MAIN_DIR/.venv/bin/python"

mkdir -p "$LOG_DIR"

is_running() {
  if [[ -f "$PID_FILE" ]]; then
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

cmd_start() {
  if is_running; then
    echo "MargaGrid dashboard already running (pid $(cat "$PID_FILE")) on $HOST:$PORT"
    return 0
  fi
  setsid nice -n 10 "$PY" -m margagrid.dashboard_server --host "$HOST" --port "$PORT" >>"$LOG_FILE" 2>&1 </dev/null &
  local pid=$!
  echo "$pid" >"$PID_FILE"
  for _ in $(seq 1 30); do
    if curl -fsS "http://$HOST:$PORT/health" >/dev/null 2>&1; then
      echo "MargaGrid dashboard started (pid $pid) at http://$HOST:$PORT"
      return 0
    fi
    sleep 0.25
  done
  echo "ERROR: MargaGrid dashboard failed to respond on http://$HOST:$PORT" >&2
  return 1
}

cmd_stop() {
  if is_running; then
    local pid
    pid="$(cat "$PID_FILE")"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.2
    done
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  echo "MargaGrid dashboard stopped"
}

cmd_status() {
  if is_running; then
    echo "RUNNING pid=$(cat "$PID_FILE") url=http://$HOST:$PORT"
    curl -fsS "http://$HOST:$PORT/health" && echo
  else
    echo "STOPPED"
    return 1
  fi
}

case "${1:-status}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status) cmd_status ;;
  *) echo "Usage: $0 {start|stop|restart|status}" >&2; exit 2 ;;
esac
