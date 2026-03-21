from __future__ import annotations

import asyncio
from typing import Any, Callable

from daimon.agent.lite_agent import LiteAgent
from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.runtime import HookAction, HookContext, ProviderHook
from daimon.agent.runtime.base import normalize_codex_like_event

HookFactory = Callable[[], ProviderHook]

GetPendingSteers = Callable[[], list[str]]


class ResumeWithPrompt(Exception):
    """Hook requests resume with new prompt (legacy fallback)"""

    def __init__(self, prompt: str):
        self.prompt = prompt
        super().__init__(f"Resume with prompt: {prompt}")


class RunFailed(Exception):
    """Hook requests run failure"""

    def __init__(self, text: str):
        self.text = text
        super().__init__(text)


class LiteRuntime:
    def __init__(self, lite_agent: LiteAgent, hook_factories: list[HookFactory] | None = None) -> None:
        self._lite_agent = lite_agent
        self._hook_factories = list(hook_factories or [])

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        *,
        force_tool: str | None = None,
        hooks: list | None = None,
    ) -> AgentResult:
        # 合并内部 hook_factories 生成的 hooks 和外部传入的 hooks
        internal_hooks = [factory() for factory in self._hook_factories]
        external_hooks = list(hooks or [])
        all_hooks = internal_hooks + external_hooks
        hook_context = HookContext(
            provider="lite",
            current_prompt=prompt,
            session_id=session_id,
            attempt=0,
        )

        steer_queue: asyncio.Queue[str] = asyncio.Queue()

        def get_pending_steers() -> list[str]:
            steers: list[str] = []
            while True:
                try:
                    steers.append(steer_queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            return steers

        async def wrapped_progress(event: dict[str, Any]) -> None:
            for normalized in normalize_codex_like_event("lite", event):
                for hook in all_hooks:
                    for action in hook.on_event(normalized, hook_context):
                        await self._apply_hook_action(action, progress_callback, steer_queue)
            if progress_callback:
                await progress_callback(event)

        return await self._lite_agent.run(
            prompt=prompt,
            session_id=session_id,
            force_tool=force_tool,
            progress_callback=wrapped_progress if progress_callback or all_hooks else None,
            get_pending_steers=get_pending_steers if all_hooks else None,
        )

    async def _apply_hook_action(
        self,
        action: HookAction,
        progress_callback: ProgressCallback | None,
        steer_queue: asyncio.Queue[str],
    ) -> None:
        if action.type == "emit_progress":
            event = action.payload.get("event")
            if progress_callback and isinstance(event, dict):
                await progress_callback(event)

        elif action.type == "resume_with_prompt":
            new_prompt = action.payload.get("prompt")
            if new_prompt:
                await steer_queue.put(new_prompt)

        elif action.type == "fail_run":
            error_text = action.payload.get("text")
            raise RunFailed(error_text)
