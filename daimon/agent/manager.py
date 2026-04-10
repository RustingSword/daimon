from __future__ import annotations

from loguru import logger

from daimon.agent.codex_provider import CodexProvider
from daimon.agent.provider import AgentProvider, AgentResult, ProgressCallback, RuntimeStatusSnapshot
from daimon.config import AgentConfig


class AgentManager:
    """Agent Manager - 根据配置选择合适的 Provider"""

    def __init__(self, config: AgentConfig, memory=None) -> None:
        self._config = config
        self._memory = memory
        self._default_provider = self.resolve_provider(config.provider)
        self._providers: dict[str, AgentProvider] = {}
        logger.info("AgentManager initialized, default_provider={}", self._default_provider)

    @property
    def default_provider(self) -> str:
        return self._default_provider

    def set_default_provider(self, provider: str) -> str:
        normalized = self.resolve_provider(provider)
        self._default_provider = normalized
        self._config.provider = normalized
        logger.info("AgentManager default provider updated to {}", normalized)
        return normalized

    def resolve_provider(self, provider: str | None) -> str:
        name = (provider or self._default_provider).strip().lower()
        if name in {"codex", "claude", "lite", "copilot"}:
            return name
        raise ValueError(f"Unknown agent provider: {provider}")

    def resolve_with_fallback(self, *providers: str | None) -> str:
        """按顺序解析 provider，遇到非法值自动跳过并回退默认 provider。"""
        for raw in providers:
            if raw is None:
                continue
            candidate = str(raw).strip()
            if not candidate:
                continue
            try:
                return self.resolve_provider(candidate)
            except ValueError:
                logger.debug("Invalid provider '{}', fallback to next candidate", candidate)
        return self._default_provider

    def _create_provider(self, provider: str) -> AgentProvider:
        """根据配置创建对应的 Provider"""
        if provider == "codex":
            logger.debug("Using Codex CLI Provider")
            return CodexProvider(self._config)

        if provider == "claude":
            logger.debug("Using Claude Agent SDK Provider")
            # 延迟导入，避免在不使用时加载 anthropic SDK
            from daimon.agent.claude_provider import ClaudeAgentProvider

            return ClaudeAgentProvider(self._config)

        if provider == "lite":
            logger.debug("Using LiteAgent (OpenAI-compatible)")
            # 延迟导入
            from daimon.agent.lite_provider import LiteAgentProvider

            return LiteAgentProvider(self._config, memory=self._memory)

        if provider == "copilot":
            logger.debug("Using Copilot CLI Provider")
            from daimon.agent.copilot_provider import CopilotProvider

            return CopilotProvider(self._config)

        raise ValueError(f"Unknown agent provider: {provider}")

    def _get_provider(self, provider: str | None) -> AgentProvider:
        name = self.resolve_provider(provider)
        existing = self._providers.get(name)
        if existing is not None:
            return existing
        created = self._create_provider(name)
        self._providers[name] = created
        return created

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        provider: str | None = None,
        hooks: list | None = None,
        warm_session: bool = False,
    ) -> AgentResult:
        """执行 AI agent 并返回结果"""
        selected_name = self.resolve_provider(provider)
        logger.debug(
            "AgentManager run provider={} session_id={} prompt_chars={}",
            selected_name,
            session_id or "-",
            len(prompt),
        )
        selected = self._get_provider(selected_name)
        return await selected.run(
            prompt,
            session_id=session_id,
            progress_callback=progress_callback,
            hooks=hooks,
            warm_session=warm_session,
        )

    async def close(self) -> None:
        for provider in self._providers.values():
            await provider.close()

    async def runtime_snapshots(self) -> list[RuntimeStatusSnapshot]:
        snapshots: list[RuntimeStatusSnapshot] = []
        for provider in self._providers.values():
            snapshots.extend(await provider.runtime_snapshots())
        return snapshots
