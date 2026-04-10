from __future__ import annotations

import asyncio
import functools
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import telegramify_markdown
from loguru import logger
from telegram import BotCommand, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from daimon.config import TelegramConfig
from daimon.event_bus import EventBus
from daimon.events import (
    TELEGRAM_COMMAND,
    TELEGRAM_MESSAGE_RECEIVED,
    TELEGRAM_MESSAGE_SENT,
    TELEGRAM_SEND,
)
from daimon.telegram.send_core import (
    is_chat_not_found_error,
    send_media_file,
)
from daimon.telegram.send_core import (
    send_text_chunks as send_text_chunks_via_bot,
)

COMMAND_SPECS = (
    ("start", "开始使用 Daimon"),
    ("help", "显示帮助信息"),
    ("restart", "重启 Daimon 服务"),
    ("switch", "切换 Claude Code provider"),
    ("new", "新建会话"),
    ("claude", "新建 Claude 会话"),
    ("codex", "新建 Codex 会话"),
    ("copilot", "新建 Copilot 会话"),
    ("compact", "压缩对话历史"),
    ("resume", "恢复历史会话"),
    ("verbosity", "设置输出详细程度"),
    ("tasks", "查看任务队列"),
    ("cancel", "取消当前任务"),
    ("kill", "强制停止当前任务"),
)
KNOWN_COMMANDS = {name for name, _description in COMMAND_SPECS}

NATURAL_COMMAND_ALIASES = {
    "重启": "restart",
    "重启服务": "restart",
}
TRAILING_PUNCTUATION_RE = re.compile(r"[。.!！?？~～]+$")


class TelegramBot:
    def __init__(self, config: TelegramConfig, event_bus: EventBus) -> None:
        self._config = config
        self._event_bus = event_bus
        self._app: Application | None = None
        self._media_dir = Path(self._config.media_dir).expanduser()

        event_bus.subscribe(TELEGRAM_SEND, self._on_send_message)

    async def start(self) -> None:
        app = ApplicationBuilder().token(self._config.token).build()
        self._register_handlers(app)

        await app.initialize()
        await app.start()

        # 设置 bot 命令列表，清除之前的所有命令
        commands = [BotCommand(name, description) for name, description in COMMAND_SPECS]
        await app.bot.set_my_commands(commands)
        logger.info("Telegram bot commands set")

        if app.updater:
            await app.updater.start_polling()
        # 只有在完全启动后才暴露给发送路径，避免未初始化时发送报错
        self._app = app
        logger.info("Telegram bot started")

    async def stop(self) -> None:
        app = self._app
        # 先置空，避免停机过程中仍被发送路径使用
        self._app = None
        if not app:
            return
        if app.updater:
            await app.updater.stop()
        await app.stop()
        await app.shutdown()
        logger.info("Telegram bot stopped")

    async def _handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        message = update.message
        text = message.text or message.caption or ""
        attachments = await self._collect_attachments(message)
        if not text and not attachments:
            return
        natural_command = _resolve_natural_command(text) if text and not attachments else None
        if natural_command:
            command, args = natural_command
            payload = {
                "chat_id": str(update.effective_chat.id) if update.effective_chat else "",
                "user_id": str(update.effective_user.id) if update.effective_user else "",
                "command": command,
                "args": args,
                "raw_text": message.text or message.caption or "",
                "message_id": message.message_id,
            }
            await self._event_bus.publish(TELEGRAM_COMMAND, payload)
            return
        payload = {
            "chat_id": str(update.effective_chat.id) if update.effective_chat else "",
            "user_id": str(update.effective_user.id) if update.effective_user else "",
            "text": text,
            "message_id": message.message_id,
            "reply_to_message_id": message.reply_to_message.message_id if message.reply_to_message else None,
            "media_group_id": message.media_group_id,
            "attachments": attachments,
        }
        logger.info(
            "Telegram message received: chat_id={} message_id={} text_len={} attachments={}",
            payload["chat_id"],
            payload["message_id"],
            len(text),
            len(attachments),
        )
        await self._event_bus.publish(TELEGRAM_MESSAGE_RECEIVED, payload)

    async def _publish_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE, command: str) -> None:
        payload = {
            "chat_id": str(update.effective_chat.id) if update.effective_chat else "",
            "user_id": str(update.effective_user.id) if update.effective_user else "",
            "command": command,
            "args": list(getattr(context, "args", []) or []),
            "raw_text": update.message.text if update.message else "",
            "message_id": update.message.message_id if update.message else None,
        }
        await self._event_bus.publish(TELEGRAM_COMMAND, payload)

    async def _handle_unknown_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        del context
        if not update.message:
            return
        raw_text = update.message.text or ""
        command, args = _parse_command_text(raw_text)
        if not command or command in KNOWN_COMMANDS:
            return
        payload = {
            "chat_id": str(update.effective_chat.id) if update.effective_chat else "",
            "user_id": str(update.effective_user.id) if update.effective_user else "",
            "command": command,
            "args": args,
            "raw_text": raw_text,
            "message_id": update.message.message_id,
        }
        await self._event_bus.publish(TELEGRAM_COMMAND, payload)

    async def _on_send_message(self, event) -> None:
        if not self._is_app_ready():
            return
        chat_id = event.payload.get("chat_id")
        if not chat_id:
            return
        media_items = event.payload.get("media") or event.payload.get("attachments") or []
        text = event.payload.get("text")
        if not text and not media_items:
            return
        meta = event.payload.get("meta") or {}
        internal_tags = event.payload.get("_internal_tags")
        if not isinstance(internal_tags, dict):
            internal_tags = {}
        parse_mode = event.payload.get("parse_mode")
        use_markdown = event.payload.get("markdown", False)
        if text:
            raw_text = text
            send_text = text
            send_parse_mode = None
            if parse_mode:
                send_parse_mode = parse_mode
            elif use_markdown:
                # 使用 telegramify-markdown 转换为 MarkdownV2 格式
                send_parse_mode = ParseMode.MARKDOWN_V2
                send_text = telegramify_markdown.markdownify(text)
            else:
                # 不使用格式化，直接发送纯文本
                send_parse_mode = None
            try:
                await self._send_text_chunks(chat_id, send_text, send_parse_mode, meta)
            except BadRequest as exc:
                if is_chat_not_found_error(exc):
                    logger.warning("Telegram chat not found (chat_id={}); drop message.", chat_id)
                    await self._emit_send_failed(
                        chat_id=chat_id,
                        kind="text",
                        error=exc,
                        internal_tags=internal_tags,
                    )
                    return
                if send_parse_mode:
                    logger.warning("Failed to send Markdown message, retrying as plain text: {}", exc)
                    try:
                        await self._send_text_chunks(chat_id, raw_text, None, meta)
                    except BadRequest as retry_exc:
                        if is_chat_not_found_error(retry_exc):
                            logger.warning("Telegram chat not found (chat_id=%s); drop message.", chat_id)
                            await self._emit_send_failed(
                                chat_id=chat_id,
                                kind="text",
                                error=retry_exc,
                                internal_tags=internal_tags,
                            )
                            return
                        await self._emit_send_failed(
                            chat_id=chat_id,
                            kind="text",
                            error=retry_exc,
                            internal_tags=internal_tags,
                        )
                        raise
                else:
                    await self._emit_send_failed(
                        chat_id=chat_id,
                        kind="text",
                        error=exc,
                        internal_tags=internal_tags,
                    )
                    raise
            except Exception as exc:
                await self._emit_send_failed(
                    chat_id=chat_id,
                    kind="text",
                    error=exc,
                    internal_tags=internal_tags,
                )
                raise
        if media_items:
            if not text:
                logger.info("Sending media-only payload to chat_id={}", chat_id)
            await self._send_media_items(
                chat_id,
                media_items,
                event.payload,
                meta=meta if isinstance(meta, dict) else {},
                internal_tags=internal_tags,
            )

    async def _send_text_chunks(self, chat_id: str, text: str, parse_mode: str | None, meta: dict) -> None:
        if not self._is_app_ready():
            return

        async def on_sent(sent) -> None:
            payload = {
                "chat_id": str(chat_id),
                "message_id": sent.message_id,
            }
            if isinstance(meta, dict):
                payload.update(meta)
            await self._event_bus.publish(TELEGRAM_MESSAGE_SENT, payload)

        await send_text_chunks_via_bot(
            self._app.bot,
            chat_id=chat_id,
            text=text,
            parse_mode=parse_mode,
            default_disable_notification=self._config.disable_notification,
            default_protect_content=self._config.protect_content,
            disable_web_page_preview=self._config.disable_web_page_preview,
            meta=meta,
            on_sent=on_sent,
            sleep_func=asyncio.sleep,
        )

    def _register_handlers(self, app: Application) -> None:
        for command, _description in COMMAND_SPECS:
            handler = functools.partial(self._publish_command, command=command)
            app.add_handler(CommandHandler(command, handler))
        app.add_handler(MessageHandler(filters.COMMAND, self._handle_unknown_command), group=1)
        media_filters = (
            filters.PHOTO
            | filters.Document.ALL
            | filters.VIDEO
            | filters.AUDIO
            | filters.VOICE
            | filters.VIDEO_NOTE
            | filters.ANIMATION
        )
        app.add_handler(MessageHandler((filters.TEXT | media_filters) & ~filters.COMMAND, self._handle_message))

    async def _collect_attachments(self, message) -> list[dict[str, Any]]:
        attachments: list[dict[str, Any]] = []

        if message.photo:
            photo = message.photo[-1]
            item = await self._download_media(
                kind="photo",
                media=photo,
                filename_hint=None,
                mime_type=None,
            )
            if item:
                attachments.append(item)

        if message.document:
            item = await self._download_media(
                kind="document",
                media=message.document,
                filename_hint=message.document.file_name,
                mime_type=message.document.mime_type,
            )
            if item:
                attachments.append(item)

        if message.video:
            item = await self._download_media(
                kind="video",
                media=message.video,
                filename_hint=message.video.file_name,
                mime_type=message.video.mime_type,
            )
            if item:
                attachments.append(item)

        if message.audio:
            item = await self._download_media(
                kind="audio",
                media=message.audio,
                filename_hint=message.audio.file_name,
                mime_type=message.audio.mime_type,
            )
            if item:
                attachments.append(item)

        if message.voice:
            item = await self._download_media(
                kind="voice",
                media=message.voice,
                filename_hint=None,
                mime_type=message.voice.mime_type,
            )
            if item:
                attachments.append(item)

        if message.video_note:
            item = await self._download_media(
                kind="video_note",
                media=message.video_note,
                filename_hint=None,
                mime_type=None,
            )
            if item:
                attachments.append(item)

        if message.animation:
            item = await self._download_media(
                kind="animation",
                media=message.animation,
                filename_hint=message.animation.file_name,
                mime_type=message.animation.mime_type,
            )
            if item:
                attachments.append(item)

        return attachments

    async def _download_media(
        self,
        *,
        kind: str,
        media,
        filename_hint: str | None,
        mime_type: str | None,
    ) -> dict[str, Any] | None:
        try:
            file_obj = await media.get_file()
            local_path = await self._save_file(file_obj, kind=kind, filename_hint=filename_hint)
        except Exception:
            logger.exception("Failed to download telegram media ({})", kind)
            return None

        file_id = getattr(media, "file_id", None)
        file_unique_id = getattr(media, "file_unique_id", None)
        return {
            "type": kind,
            "path": str(local_path),
            "file_name": filename_hint,
            "mime_type": mime_type,
            "file_id": file_id,
            "file_unique_id": file_unique_id,
        }

    async def _save_file(self, file_obj, *, kind: str, filename_hint: str | None) -> Path:
        target_dir = self._dated_media_dir("received")
        self._ensure_media_dir(target_dir)
        suffix = Path(getattr(file_obj, "file_path", "") or "").suffix
        if not suffix and filename_hint:
            suffix = Path(filename_hint).suffix

        safe_hint = _sanitize_filename(filename_hint) if filename_hint else ""
        raw_unique = getattr(file_obj, "file_unique_id", None) or getattr(file_obj, "file_id", "file")
        unique_id = _sanitize_filename(str(raw_unique))

        if safe_hint:
            filename = f"{unique_id}_{safe_hint}"
        else:
            filename = f"{kind}_{unique_id}"
        if suffix and not filename.endswith(suffix):
            filename = f"{filename}{suffix}"

        target_path = _unique_file_path(target_dir, filename)
        await file_obj.download_to_drive(custom_path=target_path)
        return target_path

    def _dated_media_dir(self, bucket: str) -> Path:
        return self._media_dir / bucket / _today_date_str()

    def _ensure_media_dir(self, path: Path | None = None) -> None:
        target = path or self._media_dir
        try:
            target.mkdir(parents=True, exist_ok=True)
        except Exception:
            logger.exception("Failed to create media dir: {}", target)

    async def _send_media_items(
        self,
        chat_id: str,
        media_items: list[dict[str, Any]],
        payload: dict,
        *,
        meta: dict[str, Any],
        internal_tags: dict[str, Any],
    ) -> None:
        if not self._is_app_ready():
            return
        logger.info("Preparing to send {} media item(s) to chat_id={}", len(media_items), chat_id)
        for item in media_items:
            path = item.get("path") or item.get("file")
            if not path:
                logger.warning("Media item missing path: {}", item)
                await self._emit_send_failed(
                    chat_id=chat_id,
                    kind="media",
                    error=ValueError("Media item missing path"),
                    internal_tags=internal_tags,
                )
                continue
            kind = (item.get("type") or "document").lower()
            caption = item.get("caption")
            parse_mode = item.get("parse_mode")
            try:
                logger.info("Sending media: type={} path={}", kind, path)
                await self._send_single_media(
                    chat_id,
                    kind,
                    path,
                    caption=caption,
                    parse_mode=parse_mode,
                    meta=meta,
                )
            except Exception as exc:
                logger.exception("Failed to send media: {}", path)
                await self._emit_send_failed(
                    chat_id=chat_id,
                    kind="media",
                    error=exc,
                    path=path,
                    internal_tags=internal_tags,
                )

    async def _send_single_media(
        self,
        chat_id: str,
        kind: str,
        path: str,
        *,
        caption: str | None = None,
        parse_mode: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        if not self._is_app_ready():
            return
        file_path = Path(path)
        if not file_path.exists():
            raise FileNotFoundError(f"Media file not found: {file_path}")
        send_path = await self._stage_outbound_media(file_path, kind=kind)

        try:

            async def on_sent(sent) -> None:
                await self._publish_message_sent(chat_id, sent.message_id, meta)

            sent = await send_media_file(
                self._app.bot,
                chat_id=chat_id,
                kind=kind,
                file_path=send_path,
                caption=caption,
                parse_mode=parse_mode,
                default_disable_notification=self._config.disable_notification,
                default_protect_content=self._config.protect_content,
                meta=meta,
                on_sent=on_sent,
                sleep_func=asyncio.sleep,
            )
            logger.info("Media sent ({}): path={} message_id={}", kind, send_path, sent.message_id)
        except BadRequest as exc:
            if is_chat_not_found_error(exc):
                logger.warning("Telegram chat not found (chat_id=%s); skip media: %s", chat_id, send_path)
                raise RuntimeError(f"Telegram chat not found: {chat_id}") from exc
            raise

    async def _stage_outbound_media(self, source_path: Path, *, kind: str) -> Path:
        target_dir = self._dated_media_dir("sent")
        self._ensure_media_dir(target_dir)
        try:
            if source_path.resolve().parent == target_dir.resolve():
                return source_path
        except Exception:
            logger.debug("Failed to resolve outbound media path: {}", source_path)

        # Keep the original suffix (e.g. ".pdf") so Telegram clients can infer the file type
        # and render previews correctly. Sanitization is applied to the stem only.
        suffix = "".join(source_path.suffixes)
        raw_name = source_path.name
        raw_stem = raw_name[: -len(suffix)] if suffix and raw_name.endswith(suffix) else source_path.stem
        safe_stem = _sanitize_filename(raw_stem)
        safe_name = f"{safe_stem}{suffix}" if suffix else safe_stem
        filename = f"{_now_file_stamp()}_{safe_name}"
        staged_path = _unique_file_path(target_dir, filename)

        try:
            await asyncio.to_thread(shutil.copy2, source_path, staged_path)
            logger.debug("Outbound media staged: source={} target={}", source_path, staged_path)
            return staged_path
        except Exception:
            logger.exception("Failed to stage outbound media, fallback to source: {}", source_path)
            return source_path

    async def _publish_message_sent(self, chat_id: str, message_id: int, meta: dict[str, Any] | None) -> None:
        payload = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
        }
        if isinstance(meta, dict):
            payload.update(meta)
        await self._event_bus.publish(TELEGRAM_MESSAGE_SENT, payload)

    async def _emit_send_failed(
        self,
        *,
        chat_id: str,
        kind: str,
        error: Exception,
        internal_tags: dict[str, Any],
        path: str | None = None,
    ) -> None:
        details: list[str] = []
        if path:
            details.append(f"path={path}")
        if internal_tags:
            details.append(f"tags={dict(internal_tags)}")
        suffix = f" ({', '.join(details)})" if details else ""
        logger.warning("Telegram send failed: kind={} chat_id={} error={}{}", kind, chat_id, error, suffix)

    def _is_app_ready(self) -> bool:
        app = self._app
        if not app or not app.bot:
            return False
        if not getattr(app, "_initialized", False):
            return False
        if not app.running:
            return False
        return True


_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_filename(name: str | None) -> str:
    if not name:
        return ""
    sanitized = _SAFE_FILENAME_RE.sub("_", name).strip("._")
    return sanitized or "file"


def _today_date_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_file_stamp() -> str:
    return datetime.now().strftime("%H%M%S_%f")


def _unique_file_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate

    suffix = candidate.suffix
    stem = candidate.stem
    index = 1
    while True:
        fallback = directory / f"{stem}_{index}{suffix}"
        if not fallback.exists():
            return fallback
        index += 1


def _normalize_command_text(text: str) -> str:
    compact = re.sub(r"\s+", "", text.strip())
    if not compact:
        return ""
    return TRAILING_PUNCTUATION_RE.sub("", compact)


def _parse_command_text(text: str) -> tuple[str | None, list[str]]:
    tokens = text.strip().split()
    if not tokens:
        return None, []
    command_token = tokens[0]
    if not command_token.startswith("/"):
        return None, []
    command = command_token[1:].split("@", 1)[0].strip().lower()
    if not command:
        return None, []
    return command, tokens[1:]


def _resolve_natural_command(text: str) -> tuple[str, list[str]] | None:
    normalized = _normalize_command_text(text)
    command = NATURAL_COMMAND_ALIASES.get(normalized)
    if not command:
        return None
    return command, []
