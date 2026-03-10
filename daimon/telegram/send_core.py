from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger
from telegram.error import NetworkError, RetryAfter

TELEGRAM_MESSAGE_MAX_CHARS = 4096
TELEGRAM_SEND_MAX_ATTEMPTS = 3
TELEGRAM_SEND_RETRY_BASE_SECONDS = 1.0

_MEDIA_EXT_PHOTO = {"png", "jpg", "jpeg", "gif", "webp"}
_MEDIA_EXT_VIDEO = {"mp4", "mov", "mkv", "webm"}
_MEDIA_EXT_AUDIO = {"mp3", "m4a", "wav", "flac", "aac", "ogg", "opus"}

OnSentCallback = Callable[[Any], Awaitable[None]]
SleepFunc = Callable[[float], Awaitable[None]]


def normalize_chat_id(value: object) -> int | str | None:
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


def tts_media_type(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in {".ogg", ".opus"}:
        return "voice"
    return "audio"


def guess_media_kind(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    if ext in _MEDIA_EXT_PHOTO:
        return "photo"
    if ext in _MEDIA_EXT_VIDEO:
        return "video"
    if ext in _MEDIA_EXT_AUDIO:
        return "audio"
    return "document"


def split_text(text: str, max_chars: int = TELEGRAM_MESSAGE_MAX_CHARS) -> list[str]:
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    buffer = ""
    for line in text.splitlines(keepends=True):
        if len(line) > max_chars:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            for idx in range(0, len(line), max_chars):
                chunks.append(line[idx : idx + max_chars])
            continue
        if len(buffer) + len(line) > max_chars:
            chunks.append(buffer)
            buffer = ""
        buffer += line
    if buffer:
        chunks.append(buffer)
    return chunks


def retry_delay(exc: RetryAfter, attempt: int) -> float:
    base = TELEGRAM_SEND_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
    retry_after = getattr(exc, "retry_after", None)
    if hasattr(retry_after, "total_seconds"):
        retry_after = retry_after.total_seconds()
    try:
        if retry_after is not None:
            return max(float(retry_after), base)
    except (TypeError, ValueError):
        logger.debug("Invalid retry_after value from Telegram: {}", retry_after)
    return base


def is_chat_not_found_error(exc: Exception) -> bool:
    return "chat not found" in str(exc).lower()


async def call_with_retry(
    action: str,
    sender: Callable[[], Awaitable[Any]],
    *,
    chat_id: str,
    path: str | None = None,
    sleep_func: SleepFunc | None = None,
) -> Any:
    sleeper = sleep_func or asyncio.sleep
    attempt = 0
    while True:
        try:
            return await sender()
        except RetryAfter as exc:
            attempt += 1
            if attempt >= TELEGRAM_SEND_MAX_ATTEMPTS:
                raise
            delay = retry_delay(exc, attempt)
            logger.warning(
                "Telegram {} rate-limited, retrying chat_id={} attempt={}/{} delay={}s path={}",
                action,
                chat_id,
                attempt + 1,
                TELEGRAM_SEND_MAX_ATTEMPTS,
                delay,
                path or "-",
            )
            await sleeper(delay)
        except NetworkError as exc:
            attempt += 1
            if attempt >= TELEGRAM_SEND_MAX_ATTEMPTS:
                raise
            delay = TELEGRAM_SEND_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
            logger.warning(
                "Telegram {} network error, retrying chat_id={} attempt={}/{} delay={}s path={} error={}",
                action,
                chat_id,
                attempt + 1,
                TELEGRAM_SEND_MAX_ATTEMPTS,
                delay,
                path or "-",
                exc,
            )
            await sleeper(delay)


def build_text_kwargs(
    *,
    chat_id: int | str,
    text: str,
    parse_mode: str | None,
    default_disable_notification: bool,
    default_protect_content: bool,
    disable_web_page_preview: bool,
    meta: dict[str, Any] | None = None,
    reply_to_message_id: int | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_notification": default_disable_notification,
        "protect_content": default_protect_content,
    }
    if disable_web_page_preview:
        kwargs["link_preview_options"] = {"is_disabled": True}
    if reply_to_message_id is not None:
        kwargs["reply_to_message_id"] = reply_to_message_id
    if meta:
        if meta.get("message_thread_id"):
            kwargs["message_thread_id"] = meta["message_thread_id"]
        if meta.get("link_preview_options"):
            kwargs["link_preview_options"] = meta["link_preview_options"]
        if meta.get("reply_parameters"):
            kwargs["reply_parameters"] = meta["reply_parameters"]
        if meta.get("reply_markup"):
            kwargs["reply_markup"] = meta["reply_markup"]
        if meta.get("disable_notification") is not None:
            kwargs["disable_notification"] = meta["disable_notification"]
        if meta.get("protect_content") is not None:
            kwargs["protect_content"] = meta["protect_content"]
        if meta.get("message_effect_id"):
            kwargs["message_effect_id"] = meta["message_effect_id"]
        if meta.get("business_connection_id"):
            kwargs["business_connection_id"] = meta["business_connection_id"]
    return kwargs


def build_media_kwargs(
    *,
    default_disable_notification: bool,
    default_protect_content: bool,
    meta: dict[str, Any] | None = None,
    reply_to_message_id: int | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "disable_notification": default_disable_notification,
        "protect_content": default_protect_content,
    }
    if reply_to_message_id is not None:
        kwargs["reply_to_message_id"] = reply_to_message_id
    if meta:
        if meta.get("message_thread_id"):
            kwargs["message_thread_id"] = meta["message_thread_id"]
        if meta.get("reply_parameters"):
            kwargs["reply_parameters"] = meta["reply_parameters"]
        if meta.get("reply_markup"):
            kwargs["reply_markup"] = meta["reply_markup"]
        if meta.get("disable_notification") is not None:
            kwargs["disable_notification"] = meta["disable_notification"]
        if meta.get("protect_content") is not None:
            kwargs["protect_content"] = meta["protect_content"]
        if meta.get("message_effect_id"):
            kwargs["message_effect_id"] = meta["message_effect_id"]
        if meta.get("business_connection_id"):
            kwargs["business_connection_id"] = meta["business_connection_id"]
    return kwargs


async def send_text_chunks(
    bot: Any,
    *,
    chat_id: int | str,
    text: str,
    parse_mode: str | None,
    default_disable_notification: bool,
    default_protect_content: bool,
    disable_web_page_preview: bool,
    meta: dict[str, Any] | None = None,
    reply_to_message_id: int | None = None,
    on_sent: OnSentCallback | None = None,
    sleep_func: SleepFunc | None = None,
) -> list[Any]:
    sent_messages: list[Any] = []
    for chunk in split_text(text, TELEGRAM_MESSAGE_MAX_CHARS):
        if not chunk:
            continue
        kwargs = build_text_kwargs(
            chat_id=chat_id,
            text=chunk,
            parse_mode=parse_mode,
            default_disable_notification=default_disable_notification,
            default_protect_content=default_protect_content,
            disable_web_page_preview=disable_web_page_preview,
            meta=meta,
            reply_to_message_id=reply_to_message_id,
        )
        sent = await call_with_retry(
            "send_message",
            lambda kwargs=kwargs: bot.send_message(**_filter_supported_kwargs(bot.send_message, kwargs)),
            chat_id=str(chat_id),
            sleep_func=sleep_func,
        )
        sent_messages.append(sent)
        if on_sent:
            await on_sent(sent)
    return sent_messages


def resolve_media_sender(kind: str) -> tuple[str, str]:
    normalized = str(kind or "document").lower()
    if normalized == "photo":
        return "send_photo", "photo"
    if normalized == "video":
        return "send_video", "video"
    if normalized == "audio":
        return "send_audio", "audio"
    if normalized == "voice":
        return "send_voice", "voice"
    if normalized == "animation":
        return "send_animation", "animation"
    if normalized == "video_note":
        return "send_video_note", "video_note"
    return "send_document", "document"


async def send_media_file(
    bot: Any,
    *,
    chat_id: int | str,
    kind: str,
    file_path: str | Path,
    caption: str | None = None,
    parse_mode: str | None = None,
    default_disable_notification: bool,
    default_protect_content: bool,
    meta: dict[str, Any] | None = None,
    reply_to_message_id: int | None = None,
    on_sent: OnSentCallback | None = None,
    sleep_func: SleepFunc | None = None,
) -> Any:
    resolved = Path(file_path).expanduser().resolve()
    method_name, payload_name = resolve_media_sender(kind)
    common_kwargs = build_media_kwargs(
        default_disable_notification=default_disable_notification,
        default_protect_content=default_protect_content,
        meta=meta,
        reply_to_message_id=reply_to_message_id,
    )

    async def _sender() -> Any:
        with resolved.open("rb") as handle:
            kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                payload_name: handle,
                **common_kwargs,
            }
            if payload_name != "video_note":
                if caption is not None:
                    kwargs["caption"] = caption
                if parse_mode is not None:
                    kwargs["parse_mode"] = parse_mode
            method = getattr(bot, method_name)
            return await method(**_filter_supported_kwargs(method, kwargs))

    sent = await call_with_retry(
        method_name,
        _sender,
        chat_id=str(chat_id),
        path=str(resolved),
        sleep_func=sleep_func,
    )
    if on_sent:
        await on_sent(sent)
    return sent


def _filter_supported_kwargs(method: Callable[..., Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return kwargs
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()):
        return kwargs
    supported = set(signature.parameters)
    return {key: value for key, value in kwargs.items() if key in supported}
