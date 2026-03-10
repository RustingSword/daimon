from __future__ import annotations

from typing import Any

from daimon.agent.provider import AgentResult
from daimon.config import AppConfig
from daimon.telegram.sender import TelegramSender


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


def _build_tts_config(config: AppConfig) -> dict[str, Any]:
    return {
        "voice": config.tts.voice,
        "rate": config.tts.rate,
        "pitch": config.tts.pitch,
        "output_dir": config.tts.output_dir,
    }


async def maybe_send_result_tts(config: AppConfig, result: AgentResult) -> dict[str, Any] | None:
    text = (result.tts_text or "").strip()
    if not text:
        return None

    sender = TelegramSender(
        bot_token=config.telegram.token,
        default_chat_id=_normalize_chat_id(config.telegram.startup_chat_id),
    )
    return await sender.send_tts(text=text, tts_config=_build_tts_config(config))
