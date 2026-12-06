#!/usr/bin/env bash
# Simple start / stop / restart / status / health helper for PGIS.
# Operates completely independently of the live paper_proc ingestion process.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_DIR}/.venv/bin/python"
CONF_DIR="${HOME}/.config/paper_processor"
PID_FILE="${PGIS_PID_FILE:-${CONF_DIR}/pgis.pid}"
LOG_FILE="${PGIS_LOG_FILE:-${CONF_DIR}/pgis.log}"
PORT="${PGIS_PORT:-8787}"
HOST="${PGIS_HOST:-0.0.0.0}"

mkdir -p "${CONF_DIR}"

is_running() {
    if [[ -f "${PID_FILE}" ]]; then
        local pid
        pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
        if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
            return 0
        fi
    fi
    return 1
}

start_pgis() {
    if is_running; then
        echo "PGIS is already running (PID $(cat "${PID_FILE}"))."
        return 0
    fi
    cd "${REPO_DIR}"
    setsid "${PYTHON}" -m pgis serve --host "${HOST}" --port "${PORT}" \
        >> "${LOG_FILE}" 2>&1 < /dev/null &
    local pid=$!
    echo "${pid}" > "${PID_FILE}"
    for _ in {1..20}; do
        if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
            echo "PGIS started (PID ${pid}) on ${HOST}:${PORT} — log: ${LOG_FILE}"
            return 0
        fi
        sleep 0.25
    done
    echo "PGIS launched (PID ${pid}); check ${LOG_FILE} if not yet ready."
}

stop_pgis() {
    if ! is_running; then
        rm -f "${PID_FILE}"
        # Fallback: stop any orphan pgis serve process without touching paper_proc!
        pkill -f "python.*-m pgis serve" 2>/dev/null || true
        echo "PGIS stopped."
        return 0
    fi
    local pid
    pid="$(cat "${PID_FILE}")"
    kill "${pid}" 2>/dev/null || true
    for _ in {1..20}; do
        if ! kill -0 "${pid}" 2>/dev/null; then
            break
        fi
        sleep 0.2
    done
    if kill -0 "${pid}" 2>/dev/null; then
        kill -9 "${pid}" 2>/dev/null || true
    fi
    rm -f "${PID_FILE}"
    echo "PGIS stopped (was PID ${pid})."
}

case "${1:-status}" in
    start)
        start_pgis
        ;;
    stop)
        stop_pgis
        ;;
    restart)
        stop_pgis
        start_pgis
        ;;
    status)
        if is_running; then
            echo "PGIS running (PID $(cat "${PID_FILE}"))"
        else
            echo "PGIS not running"
        fi
        "${PYTHON}" -m pgis status --url "http://127.0.0.1:${PORT}" 2>/dev/null || true
        ;;
    health)
        curl -fsS "http://127.0.0.1:${PORT}/health" && echo ""
        ;;
    hermes-config)
        cd "${REPO_DIR}"
        "${PYTHON}" -m pgis hermes-config --port "${PORT}"
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|health|hermes-config}"
        exit 1
        ;;
esac
