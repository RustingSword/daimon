"""Send Text Tool - 发送文本消息到 Telegram"""

from __future__ import annotations

from daimon.agent.tools.base import AgentTool, AgentToolResult
from daimon.config import AgentConfig
from daimon.telegram.sender import TelegramSender


class SendTextTool(AgentTool):
    """发送文本消息到 Telegram（用于实时进度反馈）"""

    def __init__(
        self,
        config: AgentConfig,
        *,
        bot_token: str | None = None,
        default_chat_id: int | str | None = None,
    ):
        self._config = config
        self._bot_token = bot_token
        self._default_chat_id = _normalize_chat_id(default_chat_id)

    @property
    def name(self) -> str:
        return "send_text"

    @property
    def description(self) -> str:
        return (
            "发送文本消息到 Telegram。用于长任务的实时进度通知、阶段完成提示、重要发现等。"
            "调用后会立刻发送，请避免过度使用。"
        )

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "要发送的文本内容（简洁、有信息量，建议 <100 字符）",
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

        normalized = text.strip()
        if not self._bot_token:
            return AgentToolResult(
                success=False,
                output="",
                error="send_text 即时发送尚未配置 Telegram 凭据。",
            )

        sender = TelegramSender(
            bot_token=self._bot_token,
            default_chat_id=self._default_chat_id,
        )
        result = await sender.send_text(
            text=normalized,
            chat_id=_normalize_chat_id(kwargs.get("chat_id")),
        )
        if result.get("success"):
            message_id = result.get("message_id")
            output = "文本消息已立即发送。"
            if message_id is not None:
                output = f"文本消息已立即发送，message_id={message_id}。"
            return AgentToolResult(success=True, output=output)
        return AgentToolResult(
            success=False,
            output="",
            error=str(result.get("error") or "文本消息发送失败"),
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
