"""Write Tool - 创建或覆盖文件"""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from daimon.agent.tools.base import AgentTool, AgentToolResult


class WriteTool(AgentTool):
    """Write 工具 - 创建或覆盖文件

    参考 Pi Agent 的设计：
    - 自动创建父目录
    - 覆盖现有文件
    - 支持文本内容
    """

    @property
    def name(self) -> str:
        return "write"

    @property
    def description(self) -> str:
        return "创建或覆盖文件。会自动创建父目录。注意：会覆盖现有文件！"

    def get_parameters_schema(self) -> dict:
        """返回参数 schema"""
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
                "content": {"type": "string", "description": "文件内容"},
            },
            "required": ["path", "content"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        """执行写入任务"""
        try:
            # 获取参数
            path = kwargs.get("path")
            content = kwargs.get("content", "")

            if not path:
                return AgentToolResult(success=False, output="", error="Missing required parameter: path")

            # 写入文件
            file_path = Path(path).expanduser()

            # 创建父目录
            file_path.parent.mkdir(parents=True, exist_ok=True)

            # 写入内容
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(content)

            logger.debug("WriteTool: wrote {} bytes to {}", len(content), file_path)
            return AgentToolResult(success=True, output=f"Successfully wrote {len(content)} bytes to {path}")

        except Exception as e:
            logger.exception("WriteTool execution failed")
            return AgentToolResult(success=False, output="", error=str(e))
