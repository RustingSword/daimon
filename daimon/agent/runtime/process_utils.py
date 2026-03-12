"""进程管理工具函数"""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

from loguru import logger


def find_claude_process_by_session(session_id: str, workspace_dir: str) -> int | None:
    """
    通过 session 文件查找 Claude 进程的 PID

    Args:
        session_id: Claude Code session ID
        workspace_dir: 工作目录路径

    Returns:
        进程 PID，如果未找到则返回 None
    """
    # 构造 session 文件路径
    workspace_path = Path(workspace_dir).expanduser().resolve()
    project_name = str(workspace_path).replace("/", "-")
    session_file = Path.home() / ".claude" / "projects" / project_name / f"{session_id}.jsonl"

    if not session_file.exists():
        return None

    # 方法 1: 使用 lsof（最快最准确）
    try:
        result = subprocess.run(
            ["lsof", "-t", str(session_file)],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode == 0 and result.stdout.strip():
            pids = [int(pid) for pid in result.stdout.strip().split("\n") if pid]
            if pids:
                # 验证是 claude 进程
                for pid in pids:
                    if _is_claude_process(pid):
                        return pid
    except (subprocess.TimeoutExpired, FileNotFoundError, ValueError):
        pass

    # 方法 2: 遍历 /proc (Linux fallback)
    try:
        for pid_dir in Path("/proc").iterdir():
            if not pid_dir.name.isdigit():
                continue

            pid = int(pid_dir.name)
            fd_dir = pid_dir / "fd"

            if not fd_dir.exists():
                continue

            try:
                for fd in fd_dir.iterdir():
                    try:
                        link = fd.readlink()
                        if str(session_file) in str(link):
                            if _is_claude_process(pid):
                                return pid
                    except (OSError, PermissionError):
                        continue
            except (OSError, PermissionError):
                continue
    except Exception:
        pass

    return None


def _is_claude_process(pid: int) -> bool:
    """检查 PID 是否是 claude 进程"""
    try:
        cmdline_file = Path(f"/proc/{pid}/cmdline")
        if cmdline_file.exists():
            cmdline = cmdline_file.read_text().replace("\x00", " ").lower()
            return "claude" in cmdline
    except (OSError, PermissionError):
        pass
    return False


def kill_process(pid: int, force: bool = False) -> bool:
    """
    终止进程

    Args:
        pid: 进程 PID
        force: 是否使用 SIGKILL（默认使用 SIGTERM）

    Returns:
        是否成功终止
    """
    try:
        sig = signal.SIGKILL if force else signal.SIGTERM
        os.kill(pid, sig)
        logger.info("Killed process: pid={} signal={}", pid, "SIGKILL" if force else "SIGTERM")
        return True
    except ProcessLookupError:
        logger.debug("Process not found: pid={}", pid)
        return False
    except PermissionError:
        logger.error("Permission denied to kill process: pid={}", pid)
        return False
    except Exception as e:
        logger.error("Failed to kill process: pid={} error={}", pid, e)
        return False
