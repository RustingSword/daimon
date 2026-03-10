"""Send File Tool - 发送文件到 Telegram"""

from __future__ import annotations

from pathlib import Path

from daimon.agent.tools.base import AgentTool, AgentToolResult
from daimon.config import AgentConfig
from daimon.telegram.sender import TelegramSender

_MEDIA_EXT_PHOTO = {"png", "jpg", "jpeg", "gif", "webp"}
_MEDIA_EXT_VIDEO = {"mp4", "mov", "mkv", "webm"}
_MEDIA_EXT_AUDIO = {"mp3", "m4a", "wav", "flac", "aac", "ogg", "opus"}


class SendFileTool(AgentTool):
    """发送文件到 Telegram"""

    def __init__(
        self,
        config: AgentConfig,
        *,
        bot_token: str | None = None,
        default_chat_id: int | str | None = None,
    ):
        self._workspace_dir = Path(config.workspace_dir).expanduser()
        self._bot_token = bot_token
        self._default_chat_id = _normalize_chat_id(default_chat_id)

    @property
    def name(self) -> str:
        return "send_file"

    @property
    def description(self) -> str:
        return "发送文件到 Telegram。支持图片、PDF、视频等；调用后会立刻发送。"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "文件路径列表（绝对路径或相对于 workspace 的路径）",
                },
                "chat_id": {
                    "type": "integer",
                    "description": "目标 chat_id（可选，默认发送给当前用户）",
                },
                "caption": {
                    "type": "string",
                    "description": "文件说明（可选）",
                },
            },
            "required": ["files"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        files = kwargs.get("files") or []
        caption = kwargs.get("caption")
        if not isinstance(files, list) or not files:
            return AgentToolResult(success=False, output="", error="files 不能为空（数组）")

        resolved: list[dict[str, object]] = []
        missing: list[str] = []
        for raw in files:
            if raw is None:
                continue
            candidate = Path(str(raw)).expanduser()
            if not candidate.is_absolute():
                candidate = (self._workspace_dir / candidate).resolve()
            else:
                candidate = candidate.resolve()
            if not candidate.exists() or candidate.is_dir():
                missing.append(str(raw))
                continue

            kind = _guess_media_kind(candidate)
            item: dict[str, object] = {"type": kind, "path": str(candidate)}
            if caption and not resolved and isinstance(caption, str):
                item["caption"] = caption
            resolved.append(item)

        if missing:
            return AgentToolResult(success=False, output="", error="文件不存在或不是文件: " + ", ".join(missing))
        if not resolved:
            return AgentToolResult(success=False, output="", error="未找到可发送的文件")

        chat_id = _normalize_chat_id(kwargs.get("chat_id"))
        if self._bot_token:
            sender = TelegramSender(
                bot_token=self._bot_token,
                default_chat_id=self._default_chat_id,
            )
            result = await sender.send_file(
                files=[str(item["path"]) for item in resolved],
                chat_id=chat_id,
                caption=caption if isinstance(caption, str) else None,
            )
            if result.get("success"):
                message_ids = result.get("message_ids") or []
                output = f"已立即发送 {len(resolved)} 个文件。"
                if message_ids:
                    output = f"已立即发送 {len(resolved)} 个文件，message_ids={message_ids}。"
                return AgentToolResult(success=True, output=output)
            return AgentToolResult(
                success=False,
                output="",
                error=str(result.get("error") or "文件发送失败"),
            )

        return AgentToolResult(
            success=True,
            output=f"已准备 {len(resolved)} 个文件，将在最终回复时发送。",
            media=[dict(item) for item in resolved],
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


def _guess_media_kind(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    if ext in _MEDIA_EXT_PHOTO:
        return "photo"
    if ext in _MEDIA_EXT_VIDEO:
        return "video"
    if ext in _MEDIA_EXT_AUDIO:
        return "audio"
    return "document"
