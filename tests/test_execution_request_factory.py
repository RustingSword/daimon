from __future__ import annotations

from dataclasses import dataclass

import pytest

from daimon.execution import (
    INTERACTIVE_MESSAGE_PROFILE,
    QUEUED_TASK_PROFILE,
    TRIGGER_MESSAGE_PROFILE,
    ExecutionIntent,
    ExecutionRequestFactory,
)


@dataclass(slots=True)
class _SessionRecord:
    session_id: int
    thread_id: str
    provider: str


class _FakeStorage:
    def __init__(self) -> None:
        self.message_session: _SessionRecord | None = None
        self.active_session: _SessionRecord | None = None
        self.activated: list[tuple[str, int]] = []

    async def get_message_session(self, chat_id: str, reply_to_message_id: int):
        del chat_id, reply_to_message_id
        return self.message_session

    async def activate_session(self, chat_id: str, session_id: int):
        self.activated.append((chat_id, session_id))
        return self.message_session

    async def get_session(self, chat_id: str):
        del chat_id
        return self.active_session


@pytest.mark.asyncio
async def test_interactive_message_reuses_reply_session() -> None:
    storage = _FakeStorage()
    storage.message_session = _SessionRecord(session_id=12, thread_id="thread-reply", provider="claude")
    factory = ExecutionRequestFactory(storage)

    request = await factory.build(
        ExecutionIntent(
            source="message",
            chat_id="100",
            text="继续",
            reply_to_message_id=999,
        ),
        INTERACTIVE_MESSAGE_PROFILE,
    )

    assert storage.activated == [("100", 12)]
    assert request.provider_candidates == (None, "claude")
    assert request.session_thread_id == "thread-reply"
    assert request.response_session_id == 12
    assert request.response_thread_id == "thread-reply"
    assert request.activate_on_complete is False
    assert request.with_session_prefix is True


@pytest.mark.asyncio
async def test_trigger_profile_sets_claude_default_in_request_factory() -> None:
    storage = _FakeStorage()
    factory = ExecutionRequestFactory(storage)

    request = await factory.build(
        ExecutionIntent(
            source="trigger",
            chat_id="100",
            text="run",
            requested_provider=None,
            verbosity_override="result",
        ),
        TRIGGER_MESSAGE_PROFILE,
    )

    assert request.provider_candidates == (None, "claude")
    assert request.requested_provider is None
    assert request.session_thread_id is None
    assert request.response_session_id is None
    assert request.activate_on_complete is False
    assert request.with_session_prefix is False
    assert request.verbosity_override == "result"


@pytest.mark.asyncio
async def test_queued_task_forces_new_session_and_keeps_requested_provider() -> None:
    storage = _FakeStorage()
    storage.active_session = _SessionRecord(session_id=7, thread_id="thread-old", provider="lite")
    factory = ExecutionRequestFactory(storage)

    request = await factory.build(
        ExecutionIntent(
            source="task",
            chat_id="100",
            text="整理代码",
            requested_provider="codex",
            force_new_session=True,
        ),
        QUEUED_TASK_PROFILE,
    )

    assert request.provider_candidates == ("codex",)
    assert request.session_thread_id is None
    assert request.response_session_id is None
    assert request.activate_on_start is True
    assert request.activate_on_complete is True
    assert request.reject_invalid_provider is True
