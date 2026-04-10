from __future__ import annotations

from typing import Any, Callable

from daimon.agent.provider import AgentProvider, AgentResult, ProgressCallback
from daimon.agent.runtime.copilot import (
    CopilotError,
    CopilotProcessError,
    CopilotRuntime,
    CopilotTimeoutError,
)
from daimon.config import AgentConfig

HookFactory = Callable[[], Any]


class CopilotProvider(AgentProvider):
    """GitHub Copilot CLI Provider (YOLO mode, claude-sonnet-4.6 high effort by default)"""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._hook_factories: list[HookFactory] = []
        self._runtime = CopilotRuntime(self._config, self._hook_factories)

    def register_hook_factory(self, factory: HookFactory) -> None:
        self._hook_factories.append(factory)
        self._runtime = CopilotRuntime(self._config, self._hook_factories)

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        hooks: list | None = None,
        warm_session: bool = False,
    ) -> AgentResult:
        del warm_session
        return await self._runtime.run(prompt, session_id=session_id, progress_callback=progress_callback)


__all__ = [
    "CopilotError",
    "CopilotProcessError",
    "CopilotProvider",
    "CopilotTimeoutError",
]
