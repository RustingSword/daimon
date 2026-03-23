from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from daimon.agent.provider import AgentResult
from daimon.event_bus import Event
from daimon.events import EXECUTION_REQUESTED
from daimon.pipeline.execution import AgentExecutionRunner
from daimon.pipeline.execution_pipeline import ExecutionPipeline


@dataclass(slots=True)
class _SessionRecord:
    session_id: int
    thread_id: str
    provider: str


class _FakeAgent:
    def __init__(self, *, thread_id: str = "thread-1") -> None:
        self.default_provider = "codex"
        self.last_provider: str | None = None
        self.last_session_id: str | None = None
        self.last_warm_session = False
        self.thread_id = thread_id

    def resolve_provider(self, provider: str | None) -> str:
        value = (provider or self.default_provider).strip().lower()
        if value not in {"codex", "claude", "lite"}:
            raise ValueError("invalid provider")
        return value

    def resolve_with_fallback(self, *providers: str | None) -> str:
        for value in providers:
            if not value:
                continue
            candidate = str(value).strip().lower()
            if candidate in {"codex", "claude", "lite"}:
                return candidate
        return self.default_provider

    async def run(
        self,
        prompt: str,
        session_id=None,
        progress_callback=None,
        provider=None,
        hooks=None,
        warm_session: bool = False,
    ):
        del prompt, hooks
        self.last_provider = provider
        self.last_session_id = session_id
        self.last_warm_session = warm_session
        assert progress_callback is not None
        await progress_callback({"type": "thread.started", "thread_id": self.thread_id})
        await progress_callback(
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "处理中"},
            }
        )
        return AgentResult(
            session_id=self.thread_id,
            response_text="最终结果",
            events=[],
            media=[],
        )


class _FakeStorage:
    def __init__(self) -> None:
        self.records: dict[str, _SessionRecord] = {}
        self.active_session: _SessionRecord | None = None
        self.updated_summaries: list[tuple[int, str]] = []

    async def get_message_session(self, chat_id: str, reply_to_message_id: int):
        del chat_id, reply_to_message_id
        return None

    async def activate_session(self, chat_id: str, session_id: int):
        del chat_id, session_id
        return None

    async def get_session(self, chat_id: str):
        del chat_id
        return self.active_session

    async def upsert_session(self, chat_id: str, thread_id: str, provider: str, *, set_active: bool = True):
        del set_active
        record = _SessionRecord(session_id=12, thread_id=thread_id, provider=provider)
        self.records[chat_id] = record
        return record

    async def update_session_thread_id(self, chat_id: str, old_thread_id: str, new_thread_id: str):
        del old_thread_id
        record = self.records.get(chat_id)
        if not record:
            return None
        updated = _SessionRecord(session_id=record.session_id, thread_id=new_thread_id, provider=record.provider)
        self.records[chat_id] = updated
        return updated

    async def update_session_summary(self, session_id: int, summary: str) -> None:
        self.updated_summaries.append((session_id, summary))


class _FakePromptBuilder:
    async def build(self, text: str, attachments: list, *, include_agents_instructions: bool = True) -> str:
        del attachments, include_agents_instructions
        return text


class _FakeMessenger:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, dict]] = []

    async def send_markdown(self, chat_id: str, text: str, **kwargs):
        self.messages.append((chat_id, text, kwargs))

    async def send_media(self, chat_id: str, media: list, session_id=None, thread_id=None):
        del chat_id, media, session_id, thread_id


class _FakeVerbosity:
    def __init__(self) -> None:
        self.ensured_chat_ids: list[str] = []

    async def ensure(self, chat_id: str) -> None:
        self.ensured_chat_ids.append(chat_id)


class _FakeProgressHandler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, int | None]] = []

    async def handle(self, chat_id: str, codex_event: dict, session_id=None, verbosity_override=None):
        del verbosity_override
        self.calls.append((chat_id, codex_event, session_id))


class _FakeSummarizer:
    def __init__(self, summary: str = "首条消息摘要") -> None:
        self.summary = summary
        self.prompts: list[str] = []

    async def generate_summary(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.summary


@pytest.mark.asyncio
async def test_execution_requested_message_reuses_active_session_provider() -> None:
    agent = _FakeAgent()
    storage = _FakeStorage()
    storage.active_session = _SessionRecord(session_id=7, thread_id="thread-old", provider="lite")
    progress = _FakeProgressHandler()
    messenger = _FakeMessenger()
    verbosity = _FakeVerbosity()
    pipeline = ExecutionPipeline(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        verbosity,
    )

    await pipeline.handle(
        Event(
            type=EXECUTION_REQUESTED,
            payload={
                "source": "message",
                "chat_id": "100",
                "text": "继续",
                "attachments": [],
                "requested_provider": None,
                "reply_to_message_id": None,
                "verbosity_override": None,
                "force_new_session": False,
                "execution_mode": "interactive",
            },
            created_at=datetime.now(timezone.utc),
        )
    )

    assert verbosity.ensured_chat_ids == ["100"]
    assert agent.last_provider == "lite"
    assert agent.last_session_id == "thread-old"
    assert agent.last_warm_session is False
    assert any(text == "最终结果" for _chat_id, text, _kwargs in messenger.messages)


@pytest.mark.asyncio
async def test_execution_requested_trigger_uses_requested_provider() -> None:
    agent = _FakeAgent()
    progress = _FakeProgressHandler()
    messenger = _FakeMessenger()
    verbosity = _FakeVerbosity()
    pipeline = ExecutionPipeline(
        agent,
        _FakeStorage(),
        _FakePromptBuilder(),
        progress,
        messenger,
        verbosity,
    )

    await pipeline.handle(
        Event(
            type=EXECUTION_REQUESTED,
            payload={
                "source": "trigger",
                "chat_id": "100",
                "text": "run",
                "attachments": [],
                "requested_provider": "claude",
                "reply_to_message_id": None,
                "verbosity_override": "result",
                "force_new_session": False,
                "execution_mode": "background",
            },
            created_at=datetime.now(timezone.utc),
        )
    )

    assert verbosity.ensured_chat_ids == ["100"]
    assert agent.last_provider == "claude"
    assert agent.last_warm_session is False
    assert any(text == "最终结果" for _chat_id, text, _kwargs in messenger.messages)


@pytest.mark.asyncio
async def test_execution_requested_background_task_forwards_progress() -> None:
    agent = _FakeAgent()
    storage = _FakeStorage()
    progress = _FakeProgressHandler()
    messenger = _FakeMessenger()
    verbosity = _FakeVerbosity()
    pipeline = ExecutionPipeline(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        verbosity,
    )

    event = Event(
        type=EXECUTION_REQUESTED,
        payload={
            "source": "task",
            "chat_id": "100",
            "text": "处理这个任务",
            "attachments": [],
            "requested_provider": "codex",
            "reply_to_message_id": None,
            "verbosity_override": None,
            "force_new_session": True,
            "execution_mode": "background",
        },
        created_at=datetime.now(timezone.utc),
    )

    await pipeline.handle(event)

    assert verbosity.ensured_chat_ids == ["100"]
    assert agent.last_provider == "codex"
    assert agent.last_warm_session is False
    assert any(
        event.get("type") == "item.completed"
        and event.get("item", {}).get("type") == "agent_message"
        and session_id == 12
        for _chat_id, event, session_id in progress.calls
    )
    assert event.payload["session_id"] == 12
    assert event.payload["thread_id"] == "thread-1"
    assert any(text == "最终结果" for _chat_id, text, _kwargs in messenger.messages)


@pytest.mark.asyncio
async def test_session_summary_generated_only_for_new_session_first_message() -> None:
    agent = _FakeAgent()
    storage = _FakeStorage()
    progress = _FakeProgressHandler()
    messenger = _FakeMessenger()
    verbosity = _FakeVerbosity()
    summarizer = _FakeSummarizer()
    runner = AgentExecutionRunner(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        summarizer=summarizer,
    )
    pipeline = ExecutionPipeline(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        verbosity,
        execution_runner=runner,
    )

    await pipeline.handle(
        Event(
            type=EXECUTION_REQUESTED,
            payload={
                "source": "message",
                "chat_id": "100",
                "text": "帮我分析这份日报",
                "attachments": [],
                "requested_provider": None,
                "reply_to_message_id": None,
                "verbosity_override": None,
                "force_new_session": False,
                "execution_mode": "interactive",
            },
            created_at=datetime.now(timezone.utc),
        )
    )
    await asyncio.sleep(0)

    assert agent.last_warm_session is False
    assert summarizer.prompts == ["帮我分析这份日报"]
    assert storage.updated_summaries == [(12, "首条消息摘要")]


@pytest.mark.asyncio
async def test_session_summary_not_generated_for_follow_up_message() -> None:
    agent = _FakeAgent(thread_id="thread-old")
    storage = _FakeStorage()
    storage.active_session = _SessionRecord(session_id=7, thread_id="thread-old", provider="codex")
    progress = _FakeProgressHandler()
    messenger = _FakeMessenger()
    verbosity = _FakeVerbosity()
    summarizer = _FakeSummarizer()
    runner = AgentExecutionRunner(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        summarizer=summarizer,
    )
    pipeline = ExecutionPipeline(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        verbosity,
        execution_runner=runner,
    )

    await pipeline.handle(
        Event(
            type=EXECUTION_REQUESTED,
            payload={
                "source": "message",
                "chat_id": "100",
                "text": "继续展开第二部分",
                "attachments": [],
                "requested_provider": None,
                "reply_to_message_id": None,
                "verbosity_override": None,
                "force_new_session": False,
                "execution_mode": "interactive",
            },
            created_at=datetime.now(timezone.utc),
        )
    )
    await asyncio.sleep(0)

    assert agent.last_session_id == "thread-old"
    assert agent.last_warm_session is False
    assert summarizer.prompts == []
    assert storage.updated_summaries == []


@pytest.mark.asyncio
async def test_execution_requested_interactive_claude_follow_up_enables_warm_session() -> None:
    agent = _FakeAgent(thread_id="thread-claude")
    storage = _FakeStorage()
    storage.active_session = _SessionRecord(session_id=9, thread_id="thread-claude", provider="claude")
    progress = _FakeProgressHandler()
    messenger = _FakeMessenger()
    verbosity = _FakeVerbosity()
    pipeline = ExecutionPipeline(
        agent,
        storage,
        _FakePromptBuilder(),
        progress,
        messenger,
        verbosity,
    )

    await pipeline.handle(
        Event(
            type=EXECUTION_REQUESTED,
            payload={
                "source": "message",
                "chat_id": "100",
                "text": "继续",
                "attachments": [],
                "requested_provider": None,
                "reply_to_message_id": None,
                "verbosity_override": None,
                "force_new_session": False,
                "execution_mode": "interactive",
            },
            created_at=datetime.now(timezone.utc),
        )
    )

    assert agent.last_provider == "claude"
    assert agent.last_session_id == "thread-claude"
    assert agent.last_warm_session is True
