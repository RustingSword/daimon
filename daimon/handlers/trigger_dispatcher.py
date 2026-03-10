from __future__ import annotations

from collections.abc import Awaitable, Callable

from loguru import logger

from daimon.event_bus import Event
from daimon.execution.ingress import ExecutionIngress
from daimon.formatting import normalize_verbosity

EventEnqueuer = Callable[[Event], Awaitable[None]]


class TriggerDispatcher:
    def __init__(self, enqueue_message: EventEnqueuer) -> None:
        self._enqueue_message = enqueue_message
        self._ingress = ExecutionIngress()

    async def handle(self, event: Event) -> None:
        payload = event.payload
        trigger_type = payload.get("type")
        if not trigger_type:
            logger.debug("Trigger missing type: {}", payload)
            return

        if trigger_type == "schedule":
            await self._handle_schedule(payload)
            return
        if trigger_type == "webhook":
            await self._handle_webhook(payload)
            return

        logger.debug("Unhandled trigger: {}", payload)

    async def _handle_schedule(self, payload: dict) -> None:
        chat_id = payload.get("chat_id")
        provider = _normalize_provider(payload.get("provider"))
        message = payload.get("message") or f"计划触发: {payload.get('name')}"
        verbosity = None
        raw_verbosity = payload.get("verbosity")
        if raw_verbosity:
            verbosity = normalize_verbosity(str(raw_verbosity))
        verbosity = verbosity or "result"
        await self._dispatch_to_execution(
            chat_id,
            str(message),
            verbosity=verbosity,
            provider=provider,
        )

    async def _handle_webhook(self, payload: dict) -> None:
        webhook_payload = payload.get("payload")
        logger.info("Webhook fired: {}", webhook_payload)
        if isinstance(webhook_payload, dict):
            chat_id = webhook_payload.get("chat_id")
            message = webhook_payload.get("message") or webhook_payload.get("text")
            provider = _normalize_provider(webhook_payload.get("provider"))
            await self._dispatch_to_execution(
                chat_id,
                str(message) if message else "",
                provider=provider,
            )

    async def _dispatch_to_execution(
        self,
        chat_id: str | None,
        message: str,
        *,
        verbosity: str | None = None,
        provider: str | None = None,
    ) -> None:
        if not chat_id:
            logger.warning("Trigger missing chat_id, skipping: {}", message)
            return
        if not message:
            logger.warning("Trigger missing message for chat_id={}", chat_id)
            return
        event = self._ingress.build_execution_requested(
            source="trigger",
            chat_id=chat_id,
            text=message,
            requested_provider=provider,
            verbosity_override=verbosity,
            execution_mode="background",
        )
        await self._enqueue_message(event)


def _normalize_provider(raw: object) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip().lower()
    if not value:
        return None
    return value
