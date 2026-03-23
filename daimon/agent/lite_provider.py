"""LiteAgent Provider - 适配现有 AgentProvider 接口"""

from __future__ import annotations

import re
from typing import Any

from loguru import logger

from daimon.agent.lite_agent import LiteAgent
from daimon.agent.provider import AgentProvider, AgentResult, ProgressCallback
from daimon.agent.runtime.lite import LiteRuntime
from daimon.agent.tools.bash_tool import BashTool
from daimon.agent.tools.claude_code_tool import ClaudeCodeTool
from daimon.agent.tools.codex_tool import CodexTool
from daimon.agent.tools.memory_tool import MemoryTool
from daimon.agent.tools.read_tool import ReadTool
from daimon.agent.tools.registry import AgentToolRegistry
from daimon.agent.tools.send_file_tool import SendFileTool
from daimon.agent.tools.send_text_tool import SendTextTool
from daimon.agent.tools.send_tts_tool import SendTTSTool
from daimon.agent.tools.write_tool import WriteTool
from daimon.config import AgentConfig


class LiteAgentProvider(AgentProvider):
    """LiteAgent Provider（适配现有接口）"""

    def __init__(
        self,
        config: AgentConfig,
        memory=None,
        *,
        telegram_token: str | None = None,
        default_chat_id: int | str | None = None,
        tts_config: dict[str, Any] | None = None,
        is_lite_chat: bool = False,
    ):
        self._config = config
        self._memory = memory
        self._telegram_token = telegram_token
        self._default_chat_id = default_chat_id
        self._tts_config = dict(tts_config or {})
        self._lite_agent = self._create_lite_agent(is_lite_chat=is_lite_chat)
        self._runtime = LiteRuntime(self._lite_agent)

    def _create_lite_agent(self, is_lite_chat: bool = False) -> LiteAgent:
        """创建 LiteAgent 实例"""
        registry = AgentToolRegistry()
        enabled_tools = ["read", "write", "bash"]

        # 基础工具（参考 Pi Agent）
        registry.register(ReadTool())
        registry.register(WriteTool())
        registry.register(BashTool())

        if self._memory is not None and self._memory.enabled:
            registry.register(MemoryTool(self._memory))
            enabled_tools.append("memory")

        # Telegram Tools
        registry.register(
            SendFileTool(
                self._config,
                bot_token=self._telegram_token,
                default_chat_id=self._default_chat_id,
            )
        )
        registry.register(
            SendTextTool(
                self._config,
                bot_token=self._telegram_token,
                default_chat_id=self._default_chat_id,
            )
        )
        registry.register(
            SendTTSTool(
                self._config,
                bot_token=self._telegram_token,
                default_chat_id=self._default_chat_id,
                tts_config=self._tts_config,
            )
        )
        enabled_tools.extend(["send_file", "send_text", "send_tts"])

        # Agent Tools（根据配置启用）
        if self._config.lite.enable_codex_tool:
            registry.register(CodexTool(self._config))
            enabled_tools.append("execute_codex")

        if self._config.lite.enable_claude_code_tool:
            registry.register(ClaudeCodeTool(self._config))
            enabled_tools.append("execute_claude_code")

        logger.info("LiteAgent: registered tools={}", ",".join(enabled_tools))

        return LiteAgent(self._config.lite, registry, is_lite_chat=is_lite_chat)

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        hooks: list | None = None,
        warm_session: bool = False,
    ) -> AgentResult:
        """执行任务（适配现有接口）"""
        del warm_session
        # 检查是否有强制指定的工具（如 /codex 命令）
        force_tool = self._extract_force_tool(prompt)
        if force_tool:
            prompt = self._strip_tool_prefix(prompt)
            logger.info(
                "LiteAgentProvider: force tool={} prompt={}",
                force_tool,
                self._compact_for_log(prompt),
            )

        return await self._runtime.run(
            prompt=prompt,
            session_id=session_id,
            progress_callback=progress_callback,
            force_tool=force_tool,
            hooks=hooks,
        )

    def _extract_force_tool(self, prompt: str) -> str | None:
        """提取强制指定的工具名称

        支持的格式：
        - /codex <task>
        - /claude <task>
        """
        match = re.match(r"^/(\w+)\s+", prompt)
        if match:
            tool_name = match.group(1).lower()
            # 映射命令到工具名称
            tool_map = {
                "codex": "execute_codex",
                "claude": "execute_claude_code",
            }
            return tool_map.get(tool_name)
        return None

    def _strip_tool_prefix(self, prompt: str) -> str:
        """移除工具前缀"""
        return re.sub(r"^/\w+\s+", "", prompt)

    def _compact_for_log(self, text: str, limit: int = 200) -> str:
        normalized = " ".join(str(text).split())
        if len(normalized) <= limit:
            return normalized
        return f"{normalized[:limit]}...<truncated>"
