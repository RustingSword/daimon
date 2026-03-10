from __future__ import annotations

from loguru import logger

from daimon.audio.tts import TTSService
from daimon.event_bus import EventBus
from daimon.events import TELEGRAM_SEND
from daimon.storage import Storage
from daimon.telegram.send_core import tts_media_type


class Messenger:
    def __init__(self, event_bus: EventBus, storage: Storage, tts: TTSService | None = None) -> None:
        self._event_bus = event_bus
        self._storage = storage
        self._tts = tts

    async def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        with_separator: bool = True,
        markdown: bool = False,
        parse_mode: str | None = None,
        with_session_prefix: bool = True,
        session_id: int | None = None,
        thread_id: str | None = None,
        provider: str | None = None,
        tts_hint: bool = False,
        tts_text: str | None = None,
        send_tags: dict[str, object] | None = None,
    ) -> None:
        final_text = text
        if with_session_prefix:
            final_text = await self._with_session_prefix(
                chat_id,
                text,
                with_separator=with_separator,
                session_id=session_id,
                provider=provider,
            )
        payload: dict[str, object] = {"chat_id": chat_id, "text": final_text}
        meta: dict[str, object] = {}
        if session_id is not None:
            meta["session_id"] = int(session_id)
        if thread_id:
            meta["thread_id"] = thread_id
        if meta:
            payload["meta"] = meta
        if markdown:
            payload["markdown"] = True
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if send_tags:
            payload["_internal_tags"] = dict(send_tags)
        await self._event_bus.publish(TELEGRAM_SEND, payload)
        await self._maybe_send_tts(chat_id, tts_text, meta, tts_hint)

    async def send_markdown(
        self,
        chat_id: str,
        text: str | None,
        *,
        with_separator: bool = True,
        with_session_prefix: bool = True,
        session_id: int | None = None,
        thread_id: str | None = None,
        provider: str | None = None,
        tts_hint: bool = False,
        tts_text: str | None = None,
        send_tags: dict[str, object] | None = None,
    ) -> None:
        await self.send_message(
            chat_id,
            text,
            markdown=True,
            with_separator=with_separator,
            with_session_prefix=with_session_prefix,
            session_id=session_id,
            thread_id=thread_id,
            provider=provider,
            tts_hint=tts_hint,
            tts_text=tts_text,
            send_tags=send_tags,
        )

    async def send_media(
        self,
        chat_id: str,
        media: list[dict],
        *,
        text: str | None = None,
        markdown: bool = False,
        session_id: int | None = None,
        thread_id: str | None = None,
        send_tags: dict[str, object] | None = None,
    ) -> None:
        payload: dict[str, object] = {"chat_id": chat_id, "media": media}
        if text:
            payload["text"] = text
        if markdown:
            payload["markdown"] = True
        meta: dict[str, object] = {}
        if session_id is not None:
            meta["session_id"] = int(session_id)
        if thread_id:
            meta["thread_id"] = thread_id
        if meta:
            payload["meta"] = meta
        if send_tags:
            payload["_internal_tags"] = dict(send_tags)
        await self._event_bus.publish(TELEGRAM_SEND, payload)

    async def _with_session_prefix(
        self,
        chat_id: str,
        text: str,
        *,
        with_separator: bool = True,
        session_id: int | None = None,
        provider: str | None = None,
    ) -> str:
        active_session = await self._storage.get_session(chat_id)
        active_id = active_session.session_id if active_session else None
        resolved_provider = provider
        if session_id is None:
            if not active_session:
                return text
            session_id = active_session.session_id
            resolved_provider = resolved_provider or active_session.provider
        elif resolved_provider is None:
            if active_session and active_id is not None and int(session_id) == int(active_id):
                resolved_provider = active_session.provider
            elif hasattr(self._storage, "get_session_by_id"):
                record = await self._storage.get_session_by_id(chat_id, int(session_id))
                if record:
                    resolved_provider = record.provider
        is_active = active_id is not None and int(session_id) == int(active_id)
        suffix = "*" if is_active else ""
        bare_prefix = f"[{int(session_id)}{suffix}]"
        provider_label = _format_provider_label(resolved_provider)
        prefix = f"> Session {bare_prefix} | {provider_label}"
        stripped = text.lstrip()
        first_line = stripped.splitlines()[0] if stripped else ""
        if (
            stripped.startswith(prefix)
            or stripped.startswith(bare_prefix)
            or (first_line.startswith("> Session ") and bare_prefix in first_line)
        ):
            return text
        if with_separator:
            return f"{prefix}\n\n------\n\n{text}"
        return f"{prefix}\n\n{text}"

    async def _maybe_send_tts(
        self,
        chat_id: str,
        text: str,
        meta: dict[str, object],
        tts_hint: bool,
    ) -> None:
        if not tts_hint:
            return
        if not self._tts or not self._tts.enabled:
            return
        if not text:
            return
        tts_text = text.strip()
        if not tts_text:
            return

        logger.debug(
            "TTS request received: chat_id={} text_length={} text_preview={}",
            chat_id,
            len(tts_text),
            tts_text[:100] + "..." if len(tts_text) > 100 else tts_text,
        )

        path = await self._tts.synthesize(tts_text)
        if not path:
            logger.debug("TTS synthesis failed: no path returned")
            return

        logger.debug("TTS file generated: path={} chat_id={}", path, chat_id)

        payload: dict[str, object] = {
            "chat_id": chat_id,
            "media": [{"type": tts_media_type(path), "path": path}],
        }
        if meta:
            payload["meta"] = meta

        logger.debug(
            "Sending TTS voice message: chat_id={} media_type={} path={}",
            chat_id,
            tts_media_type(path),
            path,
        )

        await self._event_bus.publish(TELEGRAM_SEND, payload)


def _format_provider_label(provider: str | None) -> str:
    value = (provider or "").strip().lower()
    if value == "codex":
        return "Codex"
    if value == "claude":
        return "Claude"
    if value == "lite":
        return "Lite"
    if not value:
        return "Unknown"
    return value.capitalize()
