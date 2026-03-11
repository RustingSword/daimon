#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_PATH="${CONFIG_PATH:-${ROOT_DIR}/config.yaml}"
PID_FILE="${ROOT_DIR}/.daimon.pid"
STOP_DELAY_SECONDS=2
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8765/health}"
STARTUP_TIMEOUT="${STARTUP_TIMEOUT:-30}"

if [ -f "${ROOT_DIR}/.env" ]; then
  set -a
  # shellcheck disable=SC1090
  source "${ROOT_DIR}/.env"
  set +a
fi

VENV_PATH="${VENV_PATH:-${ROOT_DIR}/.venv}"
PYTHON_BIN="${PYTHON_BIN:-${VENV_PATH}/bin/python}"

if [ ! -x "${PYTHON_BIN}" ]; then
  echo "Python venv not found at ${PYTHON_BIN}. Create it with: python -m venv ${VENV_PATH}" >&2
  exit 1
fi

get_pid() {
  if [ -f "${PID_FILE}" ]; then
    cat "${PID_FILE}"
  fi
}

is_running() {
  local pid=$(get_pid)
  if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
    return 0
  fi
  return 1
}

wait_for_health() {
  local timeout=${STARTUP_TIMEOUT}
  local elapsed=0

  echo "Waiting for service to be ready..."
  while [ ${elapsed} -lt ${timeout} ]; do
    if curl -sf "${HEALTH_URL}" > /dev/null 2>&1; then
      return 0
    fi
    sleep 1
    elapsed=$((elapsed + 1))
  done

  return 1
}

start() {
  if is_running; then
    echo "Daimon is already running (PID: $(get_pid))"
    exit 1
  fi

  echo "Starting Daimon..."
  nohup setsid env \
    -u CLAUDE_CODE \
    -u CLAUDECODE \
    -u CLAUDE_AGENT_SDK_VERSION \
    -u CLAUDE_CODE_ENTRYPOINT \
    -u VIRTUAL_ENV \
    PATH="${VENV_PATH}/bin:${PATH}" \
    "${PYTHON_BIN}" -m daimon --config "${CONFIG_PATH}" > /dev/null 2>&1 < /dev/null &
  local pid=$!
  echo ${pid} > "${PID_FILE}"

  if wait_for_health; then
    echo "Daimon started successfully (PID: ${pid})"
    echo "Log file: ~/.daimon/daimon.log"
    echo "Health check: ${HEALTH_URL}"
  else
    echo "Failed to start Daimon: health check timeout after ${STARTUP_TIMEOUT}s"
    if is_running; then
      echo "Process is running but not responding, killing..."
      kill "${pid}" 2>/dev/null || true
    fi
    rm -f "${PID_FILE}"
    exit 1
  fi
}

stop() {
  if ! is_running; then
    echo "Daimon is not running"
    rm -f "${PID_FILE}"
    exit 1
  fi

  local pid=$(get_pid)
  if [ "${STOP_DELAY_SECONDS}" -gt 0 ]; then
    sleep "${STOP_DELAY_SECONDS}"
  fi
  echo "Stopping Daimon (PID: ${pid})..."
  kill "${pid}"

  local timeout=10
  while [ ${timeout} -gt 0 ] && is_running; do
    sleep 1
    timeout=$((timeout - 1))
  done

  if is_running; then
    echo "Force killing Daimon..."
    kill -9 "${pid}"
    sleep 1
  fi

  rm -f "${PID_FILE}"
  echo "Daimon stopped"
}

restart() {
  echo "Restarting Daimon..."
  if is_running; then
    local pid=$(get_pid)
    if [ "${STOP_DELAY_SECONDS}" -gt 0 ]; then
      sleep "${STOP_DELAY_SECONDS}"
    fi
    echo "Stopping Daimon (PID: ${pid})..."
    kill "${pid}" 2>/dev/null || true

    local timeout=10
    while [ ${timeout} -gt 0 ] && is_running; do
      sleep 1
      timeout=$((timeout - 1))
    done

    if is_running; then
      echo "Force killing Daimon..."
      kill -9 "${pid}" 2>/dev/null || true
      sleep 1
    fi

    echo "Daimon stopped"
  else
    echo "Daimon is not running, starting fresh..."
  fi

  # 清理PID文件，确保start能正常执行
  rm -f "${PID_FILE}"

  start
}

status() {
  if is_running; then
    echo "Daimon is running (PID: $(get_pid))"
    exit 0
  else
    echo "Daimon is not running"
    exit 1
  fi
}

case "${1:-}" in
  start)
    start
    ;;
  stop)
    stop
    ;;
  restart)
    restart
    ;;
  status)
    status
    ;;
  *)
    echo "Usage: $0 {start|stop|restart|status}"
    exit 1
    ;;
esac
