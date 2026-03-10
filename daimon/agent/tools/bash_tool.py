"""Bash Tool - 执行 shell 命令"""

from __future__ import annotations

import asyncio

from loguru import logger

from daimon.agent.tools.base import AgentTool, AgentToolResult


class BashTool(AgentTool):
    """Bash 工具 - 执行 shell 命令

    参考 Pi Agent 的设计：
    - 支持超时控制
    - 捕获 stdout/stderr
    - 返回退出码
    """

    @property
    def name(self) -> str:
        return "bash"

    @property
    def description(self) -> str:
        return "执行 shell 命令。支持超时控制。"

    def get_parameters_schema(self) -> dict:
        """返回参数 schema"""
        return {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的 shell 命令"},
                "timeout": {"type": "integer", "description": "超时时间（秒，默认 30）"},
            },
            "required": ["command"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        """执行 bash 命令"""
        try:
            # 获取参数
            command = kwargs.get("command")
            if not command:
                return AgentToolResult(success=False, output="", error="Missing required parameter: command")

            timeout = int(kwargs.get("timeout", 30))

            logger.info("BashTool: executing command: {}", self._compact_for_log(str(command)))

            # 执行命令
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                stdout_text = stdout.decode("utf-8", errors="replace")
                stderr_text = stderr.decode("utf-8", errors="replace")

                if proc.returncode == 0:
                    output = stdout_text
                    if stderr_text:
                        output += f"\n[stderr]\n{stderr_text}"
                    return AgentToolResult(success=True, output=output)
                else:
                    error = f"Command failed with exit code {proc.returncode}"
                    if stderr_text:
                        error += f"\n{stderr_text}"
                    return AgentToolResult(success=False, output=stdout_text, error=error)

            except asyncio.TimeoutError:
                proc.kill()
                return AgentToolResult(success=False, output="", error=f"Command timed out after {timeout} seconds")

        except Exception as e:
            logger.exception("BashTool execution failed")
            return AgentToolResult(success=False, output="", error=str(e))

    def _compact_for_log(self, text: str, limit: int = 240) -> str:
        normalized = " ".join(str(text).split())
        if len(normalized) <= limit:
            return normalized
        return f"{normalized[:limit]}...<truncated>"
