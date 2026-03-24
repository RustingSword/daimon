"""Telegram Sender - 核心发送模块"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from loguru import logger
from telegram import Bot
from telegram.error import TelegramError
from telegram.request import HTTPXRequest

from daimon.audio.tts import TTSService
from daimon.config import TTSConfig
from daimon.telegram.send_core import (
    guess_media_kind,
    normalize_chat_id,
    send_media_file,
    send_text_chunks,
    tts_media_type,
)


class TelegramSender:
    """Telegram 发送器 - 支持文件和 TTS 发送"""

    # Large file uploads (PDF/video) need generous write_timeout.
    # Default 20s is too short; 120s covers files up to ~50MB on slow links.
    DEFAULT_WRITE_TIMEOUT = 120
    DEFAULT_READ_TIMEOUT = 30
    DEFAULT_CONNECT_TIMEOUT = 10

    def __init__(self, bot_token: str, default_chat_id: int | str | None = None):
        request = HTTPXRequest(
            connect_timeout=self.DEFAULT_CONNECT_TIMEOUT,
            read_timeout=self.DEFAULT_READ_TIMEOUT,
            write_timeout=self.DEFAULT_WRITE_TIMEOUT,
        )
        self.bot = Bot(token=bot_token, request=request)
        self.default_chat_id = normalize_chat_id(default_chat_id)

    async def send_file(
        self,
        files: list[str],
        chat_id: int | str | None = None,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        target_chat_id = normalize_chat_id(chat_id) or self.default_chat_id
        if not target_chat_id:
            return {
                "success": False,
                "message_ids": [],
                "error": "No chat_id provided and no default_chat_id configured",
            }

        if not files:
            return {"success": False, "message_ids": [], "error": "No files provided"}

        resolved_paths: list[Path] = []
        for file_path in files:
            path = Path(file_path).expanduser().resolve()
            if not path.exists():
                return {
                    "success": False,
                    "message_ids": [],
                    "error": f"File not found: {file_path}",
                }
            if not path.is_file():
                return {
                    "success": False,
                    "message_ids": [],
                    "error": f"Not a file: {file_path}",
                }
            resolved_paths.append(path)

        message_ids: list[int] = []
        try:
            for index, path in enumerate(resolved_paths):
                file_size_mb = path.stat().st_size / (1024 * 1024)
                if file_size_mb > 50:
                    return {
                        "success": False,
                        "message_ids": message_ids,
                        "error": f"File too large: {path} ({file_size_mb:.1f}MB > 50MB)",
                    }

                logger.info(
                    "Sending file: {} ({:.1f}MB) to chat_id={}",
                    path.name,
                    file_size_mb,
                    target_chat_id,
                )
                sent = await send_media_file(
                    self.bot,
                    chat_id=target_chat_id,
                    kind=guess_media_kind(path),
                    file_path=path,
                    caption=caption if index == 0 else None,
                    parse_mode=None,
                    default_disable_notification=False,
                    default_protect_content=False,
                    reply_to_message_id=reply_to_message_id,
                )
                message_ids.append(int(sent.message_id))

            return {"success": True, "message_ids": message_ids, "error": None}
        except TelegramError as e:
            logger.error("Telegram API error: {}", e)
            return {
                "success": False,
                "message_ids": message_ids,
                "error": f"Telegram API error: {e}",
            }
        except Exception as e:
            logger.exception("Failed to send file")
            return {
                "success": False,
                "message_ids": message_ids,
                "error": f"Unexpected error: {e}",
            }

    async def send_tts(
        self,
        text: str,
        chat_id: int | str | None = None,
        reply_to_message_id: int | None = None,
        tts_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        target_chat_id = normalize_chat_id(chat_id) or self.default_chat_id
        if not target_chat_id:
            return {
                "success": False,
                "message_id": None,
                "error": "No chat_id provided and no default_chat_id configured",
            }

        if not text or not text.strip():
            return {"success": False, "message_id": None, "error": "No text provided"}

        try:
            config = tts_config or {}
            output_dir_value = config.get("output_dir") or "~/.daimon/tts"
            output_dir = Path(output_dir_value).expanduser()
            tts_service = TTSService(
                TTSConfig(
                    enabled=bool(config.get("enabled", True)),
                    voice=str(config.get("voice", "zh-CN-XiaoxiaoNeural")),
                    rate=str(config.get("rate", "+0%")),
                    pitch=str(config.get("pitch", "+0Hz")),
                    timeout_seconds=int(config.get("timeout_seconds", 30)),
                    max_retries=int(config.get("max_retries", 1)),
                    retry_backoff_seconds=float(config.get("retry_backoff_seconds", 0.5)),
                    output_dir=str(output_dir),
                ),
                str(output_dir),
            )

            if not tts_service.enabled:
                logger.error("TTS service unavailable")
                return {
                    "success": False,
                    "message_id": None,
                    "error": "TTS service unavailable",
                }

            logger.info("Generating TTS for text: {}", text[:50] + "..." if len(text) > 50 else text)
            audio_path = await tts_service.synthesize(text)
            if not audio_path or not Path(audio_path).exists():
                return {
                    "success": False,
                    "message_id": None,
                    "error": "Failed to generate TTS audio",
                }

            sent = await send_media_file(
                self.bot,
                chat_id=target_chat_id,
                kind=tts_media_type(audio_path),
                file_path=audio_path,
                default_disable_notification=False,
                default_protect_content=False,
                reply_to_message_id=reply_to_message_id,
            )
            return {"success": True, "message_id": sent.message_id, "error": None}
        except TelegramError as e:
            logger.error("Telegram API error: {}", e)
            return {
                "success": False,
                "message_id": None,
                "error": f"Telegram API error: {e}",
            }
        except Exception as e:
            logger.exception("Failed to send TTS")
            return {
                "success": False,
                "message_id": None,
                "error": f"Unexpected error: {e}",
            }

    async def send_text(
        self,
        text: str,
        chat_id: int | str | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        target_chat_id = normalize_chat_id(chat_id) or self.default_chat_id
        if not target_chat_id:
            return {
                "success": False,
                "message_id": None,
                "error": "No chat_id provided and no default_chat_id configured",
            }

        if not text or not text.strip():
            return {"success": False, "message_id": None, "error": "No text provided"}

        try:
            logger.info(
                "Sending text message to chat_id={}: {}",
                target_chat_id,
                text[:50] + "..." if len(text) > 50 else text,
            )
            sent_messages = await send_text_chunks(
                self.bot,
                chat_id=target_chat_id,
                text=text,
                parse_mode=None,
                default_disable_notification=False,
                default_protect_content=False,
                disable_web_page_preview=False,
                reply_to_message_id=reply_to_message_id,
            )
            message_id = sent_messages[-1].message_id if sent_messages else None
            return {"success": True, "message_id": message_id, "error": None}
        except TelegramError as e:
            logger.error("Telegram API error: {}", e)
            return {
                "success": False,
                "message_id": None,
                "error": f"Telegram API error: {e}",
            }
        except Exception as e:
            logger.exception("Failed to send text message")
            return {
                "success": False,
                "message_id": None,
                "error": f"Unexpected error: {e}",
            }
