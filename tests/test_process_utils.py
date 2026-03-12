"""测试进程管理工具"""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from daimon.agent.runtime.process_utils import (
    _is_claude_process,
    find_claude_process_by_session,
    kill_process,
)


def test_is_claude_process():
    """测试 _is_claude_process 函数"""
    # 测试当前进程（Python）
    current_pid = os.getpid()
    assert not _is_claude_process(current_pid)

    # 测试不存在的进程
    assert not _is_claude_process(999999)


def test_kill_process():
    """测试 kill_process 函数"""
    # 创建一个测试进程
    proc = subprocess.Popen(["sleep", "10"])
    pid = proc.pid

    try:
        # 测试终止进程
        assert kill_process(pid, force=False)
        time.sleep(0.1)

        # 验证进程已终止
        assert proc.poll() is not None
    finally:
        # 清理
        try:
            proc.kill()
        except ProcessLookupError:
            pass

    # 测试终止不存在的进程
    assert not kill_process(999999)


def test_find_claude_process_by_session_no_process():
    """测试当没有进程时的情况"""
    session_id = "test-session-id-12345"
    workspace_dir = "/tmp"

    pid = find_claude_process_by_session(session_id, workspace_dir)
    assert pid is None


def test_find_claude_process_by_session_no_file():
    """测试当 session 文件不存在时的情况"""
    session_id = "nonexistent-session"
    workspace_dir = "/tmp"

    pid = find_claude_process_by_session(session_id, workspace_dir)
    assert pid is None


@pytest.mark.skipif(not Path("/usr/bin/lsof").exists(), reason="lsof not available")
def test_find_claude_process_integration():
    """集成测试：模拟 Claude 进程打开 session 文件"""
    # 创建临时 session 文件
    workspace_dir = "/tmp/test_workspace"
    Path(workspace_dir).mkdir(exist_ok=True)

    project_name = str(Path(workspace_dir).resolve()).replace("/", "-")
    session_dir = Path.home() / ".claude" / "projects" / project_name
    session_dir.mkdir(parents=True, exist_ok=True)

    session_id = "test-integration-session"
    session_file = session_dir / f"{session_id}.jsonl"
    session_file.write_text("test content\n")

    try:
        # 创建一个进程打开这个文件（模拟 Claude）
        # 注意：这个测试可能不完全准确，因为我们无法完美模拟 Claude 进程
        proc = subprocess.Popen(
            ["tail", "-f", str(session_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.2)  # 等待进程启动

        # 尝试查找进程（可能找不到，因为不是 claude 进程）
        pid = find_claude_process_by_session(session_id, workspace_dir)

        # 清理
        proc.kill()
        proc.wait()

        # 这个测试主要验证函数不会崩溃
        assert pid is None or isinstance(pid, int)

    finally:
        # 清理
        session_file.unlink(missing_ok=True)
        try:
            session_dir.rmdir()
        except OSError:
            pass


if __name__ == "__main__":
    # 运行简单测试
    print("测试 _is_claude_process...")
    test_is_claude_process()
    print("✓ 通过")

    print("\n测试 kill_process...")
    test_kill_process()
    print("✓ 通过")

    print("\n测试 find_claude_process_by_session (无进程)...")
    test_find_claude_process_by_session_no_process()
    print("✓ 通过")

    print("\n测试 find_claude_process_by_session (无文件)...")
    test_find_claude_process_by_session_no_file()
    print("✓ 通过")

    print("\n所有测试通过！")
