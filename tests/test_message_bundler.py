from __future__ import annotations

from datetime import datetime, timezone

import pytest

from daimon.event_bus import Event
from daimon.events import EXECUTION_REQUESTED, TELEGRAM_MESSAGE_RECEIVED
from daimon.execution.ingress import ExecutionIngress
from daimon.messaging.bundler import MessageBundler


@pytest.mark.asyncio
async def test_bundler_flushes_to_execution_requested_with_ingress_factory() -> None:
    ingress = ExecutionIngress()
    received: list[Event] = []

    async def enqueue(event: Event) -> None:
        received.append(event)

    bundler = MessageBundler(10, enqueue, ingress.from_telegram_payload)
    created_at = datetime.now(timezone.utc)

    await bundler.handle_event(
        Event(
            type=TELEGRAM_MESSAGE_RECEIVED,
            payload={
                "chat_id": "100",
                "user_id": "100",
                "text": "hello",
                "attachments": [],
                "reply_to_message_id": None,
            },
            created_at=created_at,
        )
    )
    await bundler.flush_all()

    assert len(received) == 1
    assert received[0].type == EXECUTION_REQUESTED
    assert received[0].payload["source"] == "message"
    assert received[0].payload["chat_id"] == "100"
    assert received[0].payload["text"] == "hello"
