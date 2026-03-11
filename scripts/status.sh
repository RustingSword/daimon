#!/bin/bash
# Daimon 状态检查脚本

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="${ROOT_DIR}/.daimon.pid"
LOG_FILE="${HOME}/.daimon/daimon.log"

if [ -f "${PID_FILE}" ]; then
    PID=$(cat "${PID_FILE}")
    if ps -p "${PID}" > /dev/null 2>&1; then
        echo "✓ Daimon 正在运行 (PID: ${PID})"
        echo ""
        echo "最近日志:"
        tail -10 "${LOG_FILE}"
    else
        echo "✗ Daimon 未运行（PID 文件存在但进程不存在）"
    fi
else
    echo "✗ Daimon 未运行（PID 文件不存在）"
fi
