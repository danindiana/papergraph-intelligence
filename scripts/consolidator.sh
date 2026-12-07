#!/usr/bin/env bash
# Lifecycle helper for the independent Paper Consolidator daemon.
# Never interferes with paper_proc_smrtevict.py or PGIS.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_DIR}/.venv/bin/python"
CONF_DIR="${HOME}/.config/paper_processor"
PID_FILE="${CONSOLIDATOR_PID_FILE:-${CONF_DIR}/paper_consolidator.pid}"
LOG_FILE="${CONSOLIDATOR_LOG_FILE:-${CONF_DIR}/paper_consolidator.log}"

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

start_daemon() {
    if is_running; then
        echo "paper_consolidator is already running (PID $(cat "${PID_FILE}"))."
        return 0
    fi
    cd "${REPO_DIR}"
    setsid "${PYTHON}" -m paper_consolidator serve \
        >> "${LOG_FILE}" 2>&1 < /dev/null &
    local pid=$!
    echo "${pid}" > "${PID_FILE}"
    sleep 0.5
    if kill -0 "${pid}" 2>/dev/null; then
        echo "paper_consolidator started (PID ${pid}) — log: ${LOG_FILE}"
    else
        echo "paper_consolidator failed to start; inspect ${LOG_FILE}"
        return 1
    fi
}

stop_daemon() {
    if ! is_running; then
        rm -f "${PID_FILE}"
        pkill -f "python.*-m paper_consolidator serve" 2>/dev/null || true
        echo "paper_consolidator stopped."
        return 0
    fi
    local pid
    pid="$(cat "${PID_FILE}")"
    kill "${pid}" 2>/dev/null || true
    for _ in {1..20}; do
        if ! kill -0 "${pid}" 2>/dev/null; then
            break
        fi
        sleep 0.25
    done
    if kill -0 "${pid}" 2>/dev/null; then
        kill -9 "${pid}" 2>/dev/null || true
    fi
    rm -f "${PID_FILE}"
    echo "paper_consolidator stopped (was PID ${pid})."
}

case "${1:-status}" in
    start)
        start_daemon
        ;;
    stop)
        stop_daemon
        ;;
    restart)
        stop_daemon
        start_daemon
        ;;
    pause)
        cd "${REPO_DIR}"
        "${PYTHON}" -m paper_consolidator pause
        ;;
    resume)
        cd "${REPO_DIR}"
        "${PYTHON}" -m paper_consolidator resume
        ;;
    status)
        if is_running; then
            echo "paper_consolidator running (PID $(cat "${PID_FILE}"))"
        else
            echo "paper_consolidator not running"
        fi
        cd "${REPO_DIR}"
        "${PYTHON}" -m paper_consolidator status 2>/dev/null || true
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|pause|resume|status}"
        exit 1
        ;;
esac
