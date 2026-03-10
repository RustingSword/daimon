"""Read Tool - 读取文件内容"""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from daimon.agent.tools.base import AgentTool, AgentToolResult


class ReadTool(AgentTool):
    """Read 工具 - 读取文件内容

    参考 Pi Agent 的设计：
    - 默认读取前 2000 行
    - 支持 offset/limit 参数
    - 自动处理文本和二进制文件
    """

    @property
    def name(self) -> str:
        return "read"

    @property
    def description(self) -> str:
        return "读取文件内容。支持指定起始行号和读取行数。"

    def get_parameters_schema(self) -> dict:
        """返回参数 schema"""
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "offset": {"type": "integer", "description": "起始行号（默认 0）"},
                "limit": {"type": "integer", "description": "读取行数（默认 2000）"},
            },
            "required": ["path"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        """执行读取任务"""
        try:
            # 获取参数
            path = kwargs.get("path")
            if not path:
                return AgentToolResult(success=False, output="", error="Missing required parameter: path")

            offset = int(kwargs.get("offset", 0))
            limit = int(kwargs.get("limit", 2000))

            # 读取文件
            file_path = Path(path).expanduser()
            if not file_path.exists():
                return AgentToolResult(success=False, output="", error=f"File not found: {path}")

            if not file_path.is_file():
                return AgentToolResult(success=False, output="", error=f"Not a file: {path}")

            # 读取内容
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                    total_lines = len(lines)
                    selected_lines = lines[offset : offset + limit]
                    content = "".join(selected_lines)

                    # 添加元信息
                    meta = f"File: {path}\n"
                    meta += f"Lines: {offset + 1}-{offset + len(selected_lines)} of {total_lines}\n"
                    meta += "-" * 40 + "\n"

                    return AgentToolResult(success=True, output=meta + content)
            except UnicodeDecodeError:
                # 二进制文件
                return AgentToolResult(success=False, output="", error=f"Cannot read binary file: {path}")

        except Exception as e:
            logger.exception("ReadTool execution failed")
            return AgentToolResult(success=False, output="", error=str(e))
