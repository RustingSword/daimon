"""Send TTS Tool - 发送 TTS 语音到 Telegram"""

from __future__ import annotations

from typing import Any

from daimon.agent.tools.base import AgentTool, AgentToolResult
from daimon.config import AgentConfig
from daimon.telegram.sender import TelegramSender


class SendTTSTool(AgentTool):
    """发送 TTS 语音到 Telegram"""

    def __init__(
        self,
        config: AgentConfig,
        *,
        bot_token: str | None = None,
        default_chat_id: int | str | None = None,
        tts_config: dict[str, Any] | None = None,
    ):
        self._config = config
        self._bot_token = bot_token
        self._default_chat_id = _normalize_chat_id(default_chat_id)
        self._tts_config = dict(tts_config or {})

    @property
    def name(self) -> str:
        return "send_tts"

    @property
    def description(self) -> str:
        return "发送 TTS 语音消息到 Telegram。调用后会立刻发送，请在内容确认后再调用。"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "要转换为语音的文本（避免 URL、代码等不适合语音的内容）",
                },
                "chat_id": {
                    "type": "integer",
                    "description": "目标 chat_id（可选，默认发送给当前用户）",
                },
            },
            "required": ["text"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        text = kwargs.get("text", "")
        if not isinstance(text, str) or not text.strip():
            return AgentToolResult(success=False, output="", error="text 不能为空")

        tts_text = text.strip()
        chat_id = _normalize_chat_id(kwargs.get("chat_id"))
        if self._bot_token:
            sender = TelegramSender(
                bot_token=self._bot_token,
                default_chat_id=self._default_chat_id,
            )
            result = await sender.send_tts(
                text=tts_text,
                chat_id=chat_id,
                tts_config=self._tts_config,
            )
            if result.get("success"):
                message_id = result.get("message_id")
                output = "TTS 语音已立即发送。"
                if message_id is not None:
                    output = f"TTS 语音已立即发送，message_id={message_id}。"
                return AgentToolResult(success=True, output=output)
            return AgentToolResult(
                success=False,
                output="",
                error=str(result.get("error") or "TTS 发送失败"),
            )

        return AgentToolResult(
            success=True,
            output="已准备 TTS 语音，将在最终回复时发送。",
            tts_text=tts_text,
        )


def _normalize_chat_id(value: object) -> int | str | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return text
