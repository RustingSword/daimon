"""Agent Tool 抽象基类"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentToolResult:
    """Agent 工具执行结果"""

    success: bool
    output: str
    session_id: str | None = None
    error: str | None = None
    media: list[dict[str, Any]] = field(default_factory=list)
    tts_text: str | None = None


class AgentTool(ABC):
    """Agent 工具抽象基类（类似 ZeroClaw 的 trait）"""

    @property
    @abstractmethod
    def name(self) -> str:
        """工具名称"""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """工具描述（用于 LLM 理解）"""
        pass

    def get_parameters_schema(self) -> dict:
        """返回工具的参数 schema（OpenAI function calling 格式）

        子类可以重写此方法来定义具体的参数。
        默认返回通用的 task 参数。
        """
        return {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要执行的任务描述"},
                "session_id": {"type": "string", "description": "会话 ID（可选）"},
            },
            "required": ["task"],
        }

    @abstractmethod
    async def execute(self, **kwargs) -> AgentToolResult:
        """执行任务

        Args:
            **kwargs: 工具参数（根据 get_parameters_schema 定义）
        """
        pass
