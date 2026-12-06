#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/telekeep"
PID_FILE="$STATE_DIR/telekeep.pid"
LOG_FILE="$STATE_DIR/telekeep.log"

mkdir -p "$STATE_DIR"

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

cmd="${1:-status}"

case "$cmd" in
  start)
    if is_running; then
      echo "TeleKeep is already running (PID $(cat "$PID_FILE"))."
      exit 0
    fi
    cd "$SCRIPT_DIR"
    nohup python3 -m telekeep.app >"$LOG_FILE" 2>&1 < /dev/null &
    pid=$!
    echo "$pid" >"$PID_FILE"
    sleep 1
    if kill -0 "$pid" 2>/dev/null; then
      echo "TeleKeep started in background (PID $pid)."
      echo "Web Gallery: http://127.0.0.1:8765"
      echo "Logs: $LOG_FILE"
    else
      echo "Failed to start TeleKeep. Check logs at $LOG_FILE"
      exit 1
    fi
    ;;
  stop)
    if ! is_running; then
      rm -f "$PID_FILE"
      echo "TeleKeep is not running."
      exit 0
    fi
    pid="$(cat "$PID_FILE")"
    kill "$pid"
    for _ in {1..20}; do
      if ! kill -0 "$pid" 2>/dev/null; then
        break
      fi
      sleep 0.2
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
    echo "TeleKeep stopped."
    ;;
  restart)
    "$0" stop
    "$0" start
    ;;
  status)
    if is_running; then
      echo "TeleKeep is running (PID $(cat "$PID_FILE"))."
      echo "Logs: $LOG_FILE"
    else
      echo "TeleKeep is stopped."
    fi
    ;;
  logs)
    touch "$LOG_FILE"
    tail -n 50 -f "$LOG_FILE"
    ;;
  *)
    echo "Usage: $0 {start|stop|restart|status|logs}"
    exit 1
    ;;
esac
