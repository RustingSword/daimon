from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

# 进度回调函数类型：接收事件字典
ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(slots=True)
class AgentResult:
    """Agent 执行结果"""

    session_id: str | None
    response_text: str
    events: list[dict[str, Any]]
    media: list[dict[str, Any]]
    tts_text: str | None = None

    @property
    def thread_id(self) -> str | None:
        """thread_id 是 session_id 的别名，用于向后兼容"""
        return self.session_id


class AgentProvider(ABC):
    """Agent Provider 抽象基类"""

    @abstractmethod
    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        hooks: list[Any] | None = None,
    ) -> AgentResult:
        """
        执行 AI agent 并返回结果

        Args:
            prompt: 用户提示
            session_id: 会话 ID（用于恢复之前的会话）
            progress_callback: 进度回调函数
            hooks: Hook 实例列表（可选）

        Returns:
            AgentResult: 执行结果
        """
        pass
