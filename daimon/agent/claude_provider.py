from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from daimon.agent.claude_adapter import ClaudeCodexEventAdapter
from daimon.agent.claude_env import load_dotenv_overrides
from daimon.agent.hooks.tool_param_loop import ToolParamLoopHook
from daimon.agent.provider import AgentProvider, AgentResult, ProgressCallback, RuntimeStatusSnapshot
from daimon.agent.runtime import ProviderHook
from daimon.agent.runtime.claude import ClaudeConversation, ClaudeRuntime
from daimon.config import AgentConfig

HookFactory = Callable[[], Any]


class _ClaudeSessionActor:
    def __init__(self, conversation: ClaudeConversation) -> None:
        self._conversation = conversation
        self._lock = asyncio.Lock()
        self._last_used = time.monotonic()
        self._expiry_task: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def session_id(self) -> str | None:
        return self._conversation.session_id

    @property
    def last_used(self) -> float:
        return self._last_used

    @property
    def closed(self) -> bool:
        return self._closed

    async def run_turn(
        self,
        prompt: str,
        *,
        progress_callback: ProgressCallback | None = None,
        hooks: list[ProviderHook] | None = None,
    ) -> tuple[AgentResult, bool]:
        self.cancel_expiry()
        async with self._lock:
            result, reusable = await self._conversation.run_turn(
                prompt,
                progress_callback=progress_callback,
                hooks=hooks,
            )
            self._last_used = time.monotonic()
            return result, reusable

    def cancel_expiry(self) -> None:
        if self._expiry_task is not None:
            self._expiry_task.cancel()
            self._expiry_task = None

    def schedule_expiry(
        self,
        ttl_seconds: float,
        on_expire: Callable[["_ClaudeSessionActor", str, float], Any],
    ) -> None:
        self.cancel_expiry()
        if self._closed or ttl_seconds <= 0:
            return
        session_id = self.session_id
        if not session_id:
            return
        idle_since = self._last_used
        self._expiry_task = asyncio.create_task(
            self._expire_after(ttl_seconds, on_expire, session_id, idle_since)
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel_expiry()
        await self._conversation.close()

    async def _expire_after(
        self,
        ttl_seconds: float,
        on_expire: Callable[["_ClaudeSessionActor", str, float], Any],
        session_id: str,
        idle_since: float,
    ) -> None:
        try:
            await asyncio.sleep(ttl_seconds)
            await on_expire(self, session_id, idle_since)
        except asyncio.CancelledError:
            raise
        except Exception:
            return


class ClaudeAgentProvider(AgentProvider):
    """Claude Agent SDK Provider"""

    _WARM_SESSION_IDLE_SECS = 90.0
    _WARM_SESSION_MAX = 1

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._agent_message_max_chars = 200
        self._adapter = ClaudeCodexEventAdapter(agent_message_max_chars=self._agent_message_max_chars)
        self._hook_factories: list[HookFactory] = [lambda: ToolParamLoopHook(threshold=3, max_auto_recovery_attempts=1)]
        self._runtime = ClaudeRuntime(self._config, self._adapter, self._hook_factories)
        self._warm_sessions: dict[str, _ClaudeSessionActor] = {}
        self._warm_lock = asyncio.Lock()

    def register_hook_factory(self, factory: HookFactory) -> None:
        self._hook_factories.append(factory)
        self._runtime = ClaudeRuntime(self._config, self._adapter, self._hook_factories)

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        hooks: list | None = None,
        warm_session: bool = False,
    ) -> AgentResult:
        provider_hooks = [hook for hook in (hooks or []) if hasattr(hook, "on_event")]
        if not warm_session:
            return await self._runtime.run(
                prompt,
                session_id=session_id,
                progress_callback=progress_callback,
                hooks=provider_hooks,
            )
        return await self._run_with_warm_session(
            prompt,
            session_id=session_id,
            progress_callback=progress_callback,
            hooks=provider_hooks,
        )

    async def close(self) -> None:
        async with self._warm_lock:
            actors = list(self._warm_sessions.values())
            self._warm_sessions.clear()
        for actor in actors:
            await actor.close()

    async def runtime_snapshots(self) -> list[RuntimeStatusSnapshot]:
        now = time.monotonic()
        async with self._warm_lock:
            actors = list(self._warm_sessions.values())
        snapshots: list[RuntimeStatusSnapshot] = []
        for actor in actors:
            snapshots.append(
                RuntimeStatusSnapshot(
                    provider="claude",
                    kind="warm_session",
                    session_id=actor.session_id,
                    state="idle",
                    idle_seconds=max(0.0, now - actor.last_used),
                )
            )
        snapshots.sort(key=lambda item: (item.idle_seconds or 0.0), reverse=True)
        return snapshots

    async def _run_with_warm_session(
        self,
        prompt: str,
        *,
        session_id: str | None,
        progress_callback: ProgressCallback | None,
        hooks: list[ProviderHook],
    ) -> AgentResult:
        actor = await self._take_warm_actor(session_id)
        try:
            result, reusable = await actor.run_turn(
                prompt,
                progress_callback=progress_callback,
                hooks=hooks,
            )
        except BaseException:
            await actor.close()
            raise

        final_session_id = result.session_id or actor.session_id
        if reusable and final_session_id:
            await self._return_warm_actor(final_session_id, actor)
        else:
            await actor.close()
        return result

    async def _take_warm_actor(self, session_id: str | None) -> _ClaudeSessionActor:
        now = time.monotonic()
        to_close: list[_ClaudeSessionActor] = []
        actor: _ClaudeSessionActor | None = None
        async with self._warm_lock:
            to_close.extend(self._pop_expired_locked(now))
            if session_id:
                cached = self._warm_sessions.pop(session_id, None)
                if cached is not None:
                    actor = cached
        for item in to_close:
            await item.close()
        if actor is not None:
            actor.cancel_expiry()
            return actor
        return _ClaudeSessionActor(self._runtime.create_conversation(session_id=session_id))

    async def _return_warm_actor(self, session_id: str, actor: _ClaudeSessionActor) -> None:
        now = time.monotonic()
        to_close: list[_ClaudeSessionActor] = []
        async with self._warm_lock:
            to_close.extend(self._pop_expired_locked(now))
            existing = self._warm_sessions.pop(session_id, None)
            if existing is not None and existing is not actor:
                to_close.append(existing)
            while len(self._warm_sessions) >= self._WARM_SESSION_MAX:
                oldest_key = next(iter(self._warm_sessions))
                oldest = self._warm_sessions.pop(oldest_key)
                to_close.append(oldest)
            self._warm_sessions[session_id] = actor
        for item in to_close:
            await item.close()
        actor.schedule_expiry(self._WARM_SESSION_IDLE_SECS, self._expire_actor)

    async def _expire_actor(self, actor: _ClaudeSessionActor, session_id: str, idle_since: float) -> None:
        removed: _ClaudeSessionActor | None = None
        async with self._warm_lock:
            cached = self._warm_sessions.get(session_id)
            if cached is actor and abs(cached.last_used - idle_since) < 1e-6:
                removed = self._warm_sessions.pop(session_id, None)
        if removed is not None:
            await removed.close()

    def _pop_expired_locked(self, now: float) -> list[_ClaudeSessionActor]:
        expired: list[_ClaudeSessionActor] = []
        for session_id, actor in list(self._warm_sessions.items()):
            if now - actor.last_used <= self._WARM_SESSION_IDLE_SECS:
                continue
            expired.append(self._warm_sessions.pop(session_id))
        return expired

    def _extract_user_message_for_log(self, prompt: str) -> str:
        return self._adapter.extract_user_message_for_log(prompt)

    def _compact_for_log(self, text: str, limit: int = 200) -> str:
        return self._adapter.compact_for_log(text, limit=limit)

    def _message_to_dict(self, message: Any) -> dict[str, Any]:
        return self._adapter.message_to_dict(message)

    def _convert_to_codex_events(self, message: Any) -> list[dict[str, Any]]:
        return self._adapter.convert_to_codex_events(message)

    def _assistant_text(self, message) -> str:
        return self._adapter.assistant_text(message)


_load_dotenv_overrides = load_dotenv_overrides
