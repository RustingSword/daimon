"""Codex Agent Tool - 处理复杂代码任务"""

from __future__ import annotations

from loguru import logger

from daimon.agent.tools.base import AgentTool, AgentToolResult
from daimon.config import AgentConfig


class CodexTool(AgentTool):
    """Codex 工具 - 调用 Codex CLI 处理复杂代码任务"""

    def __init__(self, config: AgentConfig):
        self._config = config

    @property
    def name(self) -> str:
        return "execute_codex"

    @property
    def description(self) -> str:
        return """执行复杂的代码生成、重构、调试任务。
适用于：
- 多文件代码修改和重构
- 架构设计和实现
- 复杂算法实现
- 需要多步骤推理的代码任务

不适用于：
- 简单的单文件代码生成
- 简单问答
- 文件读写操作"""

    def get_parameters_schema(self) -> dict:
        """返回参数 schema"""
        return {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要执行的代码任务描述"},
                "session_id": {"type": "string", "description": "会话 ID（可选，用于恢复之前的会话）"},
            },
            "required": ["task"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        """执行 Codex 任务"""
        try:
            task = kwargs.get("task")
            session_id = kwargs.get("session_id")

            if not task:
                return AgentToolResult(success=False, output="", error="Missing required parameter: task")

            # 调用现有的 CodexProvider
            from daimon.agent.codex_provider import CodexProvider

            task_text = str(task)
            logger.info(
                "CodexTool: execute session_id={} task_chars={}",
                session_id or "-",
                len(task_text),
            )
            logger.debug("CodexTool task preview: {}", self._compact_for_log(task_text))
            provider = CodexProvider(self._config)
            result = await provider.run(task, session_id=session_id)

            return AgentToolResult(
                success=True,
                output=result.response_text,
                session_id=result.session_id,
                media=result.media,
                tts_text=result.tts_text,
            )
        except Exception as e:
            logger.exception("CodexTool execution failed")
            return AgentToolResult(success=False, output="", error=str(e))

    def _compact_for_log(self, text: str, limit: int = 200) -> str:
        normalized = " ".join(str(text).split())
        if len(normalized) <= limit:
            return normalized
        return f"{normalized[:limit]}...<truncated>"
