from __future__ import annotations

from typing import Any, Callable

from daimon.agent.claude_adapter import ClaudeCodexEventAdapter
from daimon.agent.claude_env import load_dotenv_overrides
from daimon.agent.hooks.tool_param_loop import ToolParamLoopHook
from daimon.agent.provider import AgentProvider, AgentResult, ProgressCallback, RuntimeStatusSnapshot
from daimon.agent.runtime import ProviderHook
from daimon.agent.runtime.claude import ClaudeRuntime
from daimon.config import AgentConfig

HookFactory = Callable[[], Any]


class ClaudeAgentProvider(AgentProvider):
    """Claude Agent SDK Provider"""

    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._agent_message_max_chars = 200
        self._adapter = ClaudeCodexEventAdapter(agent_message_max_chars=self._agent_message_max_chars)
        self._hook_factories: list[HookFactory] = [lambda: ToolParamLoopHook(threshold=3, max_auto_recovery_attempts=1)]
        self._runtime = ClaudeRuntime(self._config, self._adapter, self._hook_factories)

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
        return await self._runtime.run(
            prompt,
            session_id=session_id,
            progress_callback=progress_callback,
            hooks=provider_hooks,
        )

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
