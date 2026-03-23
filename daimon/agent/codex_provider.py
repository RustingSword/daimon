from __future__ import annotations

import asyncio
from typing import Any, Callable

from daimon.agent.provider import AgentProvider, AgentResult, ProgressCallback
from daimon.agent.runtime.codex import (
    CodexError,
    CodexProcessError,
    CodexRuntime,
    CodexTimeoutError,
)
from daimon.agent.runtime.codex import (
    coerce_text as _coerce_text,
)
from daimon.agent.runtime.codex import (
    extract_response_text as _extract_response_text,
)
from daimon.agent.runtime.codex import (
    extract_thread_id as _extract_thread_id,
)
from daimon.config import AgentConfig

HookFactory = Callable[[], Any]


class CodexProvider(AgentProvider):
    """Codex CLI Provider"""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._hook_factories: list[HookFactory] = []
        self._runtime = CodexRuntime(self._config, self._hook_factories)

    def register_hook_factory(self, factory: HookFactory) -> None:
        self._hook_factories.append(factory)
        self._runtime = CodexRuntime(self._config, self._hook_factories)

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        hooks: list | None = None,
        warm_session: bool = False,
    ) -> AgentResult:
        del warm_session
        # CodexProvider 暂不支持 hooks，忽略该参数
        return await self._runtime.run(prompt, session_id=session_id, progress_callback=progress_callback)

    async def _run_once(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> AgentResult:
        return await self._runtime._run_once(prompt, session_id=session_id, progress_callback=progress_callback)

    async def _read_stdout_with_callback(
        self,
        stdout: asyncio.StreamReader | None,
        events: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
    ) -> None:
        await self._runtime._read_stdout_with_callback(stdout, events, progress_callback)

    async def _read_stderr(
        self,
        stderr: asyncio.StreamReader | None,
        lines: list[str],
    ) -> None:
        await self._runtime._read_stderr(stderr, lines)

    def _backoff(self, attempt: int) -> float:
        return self._runtime._backoff(attempt)

    def _build_command(self, prompt: str, session_id: str | None) -> list[str]:
        return self._runtime._build_command(prompt, session_id)


__all__ = [
    "CodexError",
    "CodexProcessError",
    "CodexProvider",
    "CodexTimeoutError",
    "_coerce_text",
    "_extract_response_text",
    "_extract_thread_id",
]
