from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from daimon.event_bus import Event
from daimon.events import EXECUTION_REQUESTED


class ExecutionIngress:
    def from_telegram_payload(
        self, payload: dict[str, Any], *, created_at: datetime | None = None
    ) -> Event:
        reply_to_message_id = payload.get("reply_to_message_id")
        return self.build_execution_requested(
            source="message",
            chat_id=payload.get("chat_id"),
            text=payload.get("text") or "",
            attachments=list(payload.get("attachments") or []),
            reply_to_message_id=(
                reply_to_message_id if isinstance(reply_to_message_id, int) else None
            ),
            execution_mode="interactive",
            created_at=created_at,
        )

    def from_trigger_payload(
        self, payload: dict[str, Any], *, created_at: datetime | None = None
    ) -> Event:
        verbosity_override = payload.get("verbosity")
        if verbosity_override is None:
            verbosity_override = payload.get("verbosity_override")
        return self.build_execution_requested(
            source="trigger",
            chat_id=payload.get("chat_id"),
            text=payload.get("text") or "",
            attachments=list(payload.get("attachments") or []),
            requested_provider=payload.get("requested_provider", payload.get("provider")),
            verbosity_override=str(verbosity_override) if verbosity_override else None,
            execution_mode="background",
            created_at=created_at,
        )

    def from_task_payload(
        self, payload: dict[str, Any], *, created_at: datetime | None = None
    ) -> Event:
        return self.build_execution_requested(
            source="task",
            chat_id=payload.get("chat_id"),
            text=payload.get("task") or payload.get("text") or "",
            requested_provider=payload.get("requested_provider", payload.get("provider")),
            force_new_session=True,
            execution_mode="background",
            created_at=created_at,
        )

    def build_execution_requested(
        self,
        *,
        source: str,
        chat_id: object | None,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        requested_provider: object | None = None,
        reply_to_message_id: int | None = None,
        verbosity_override: str | None = None,
        force_new_session: bool = False,
        execution_mode: str,
        created_at: datetime | None = None,
    ) -> Event:
        normalized_provider = None
        if requested_provider is not None:
            normalized_provider = str(requested_provider)
        return Event(
            type=EXECUTION_REQUESTED,
            payload={
                "source": str(source),
                "chat_id": "" if chat_id is None else str(chat_id),
                "text": str(text),
                "attachments": list(attachments or []),
                "requested_provider": normalized_provider,
                "reply_to_message_id": reply_to_message_id,
                "verbosity_override": verbosity_override,
                "force_new_session": bool(force_new_session),
                "execution_mode": str(execution_mode),
            },
            created_at=created_at or datetime.now(timezone.utc),
        )
