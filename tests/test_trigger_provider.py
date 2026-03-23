from __future__ import annotations

import unittest
from datetime import datetime, timezone

from daimon.agent.provider import AgentResult
from daimon.config import _parse_triggers
from daimon.event_bus import Event
from daimon.events import EXECUTION_REQUESTED
from daimon.handlers.trigger_dispatcher import TriggerDispatcher
from daimon.pipeline.execution_pipeline import ExecutionPipeline


class TriggerConfigProviderTest(unittest.TestCase):
    def test_parse_scheduler_provider(self) -> None:
        cfg = _parse_triggers(
            {
                "scheduler": [
                    {
                        "name": "daily",
                        "cron": "0 9 * * *",
                        "message": "hello",
                        "provider": "claude",
                    }
                ]
            }
        )
        self.assertEqual(len(cfg.scheduler), 1)
        self.assertEqual(cfg.scheduler[0].provider, "claude")


class TriggerDispatcherProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_provider_forwarded_to_execution_requested(self) -> None:
        received: list[Event] = []

        async def enqueue_message(event: Event) -> None:
            received.append(event)

        dispatcher = TriggerDispatcher(enqueue_message)

        await dispatcher.handle(
            Event(
                type="trigger.fired",
                payload={
                    "type": "schedule",
                    "name": "nightly",
                    "chat_id": "100",
                    "message": "run task",
                    "provider": "claude",
                },
                created_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].type, EXECUTION_REQUESTED)
        self.assertEqual(received[0].payload.get("source"), "trigger")
        self.assertEqual(received[0].payload.get("execution_mode"), "background")
        self.assertEqual(received[0].payload.get("requested_provider"), "claude")

    async def test_schedule_without_provider_leaves_requested_provider_empty_for_request_factory(self) -> None:
        received: list[Event] = []

        async def enqueue_message(event: Event) -> None:
            received.append(event)

        dispatcher = TriggerDispatcher(enqueue_message)

        await dispatcher.handle(
            Event(
                type="trigger.fired",
                payload={
                    "type": "schedule",
                    "name": "nightly",
                    "chat_id": "100",
                    "message": "run task",
                },
                created_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].type, EXECUTION_REQUESTED)
        self.assertIsNone(received[0].payload.get("requested_provider"))

    async def test_schedule_invalid_provider_is_forwarded_and_resolved_later(self) -> None:
        received: list[Event] = []

        async def enqueue_message(event: Event) -> None:
            received.append(event)

        dispatcher = TriggerDispatcher(enqueue_message)

        await dispatcher.handle(
            Event(
                type="trigger.fired",
                payload={
                    "type": "schedule",
                    "name": "nightly",
                    "chat_id": "100",
                    "message": "run task",
                    "provider": "invalid-provider",
                },
                created_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].type, EXECUTION_REQUESTED)
        self.assertEqual(received[0].payload.get("requested_provider"), "invalid-provider")


class _FakeAgent:
    def __init__(self) -> None:
        self.default_provider = "codex"
        self.last_provider: str | None = None

    def resolve_provider(self, provider: str | None) -> str:
        value = (provider or self.default_provider).strip().lower()
        if value not in {"codex", "claude", "lite"}:
            raise ValueError("invalid provider")
        return value

    def resolve_with_fallback(self, *providers: str | None) -> str:
        for value in providers:
            if value is None:
                continue
            candidate = str(value).strip().lower()
            if not candidate:
                continue
            try:
                return self.resolve_provider(candidate)
            except ValueError:
                continue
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
        del prompt, session_id, progress_callback, hooks, warm_session
        self.last_provider = provider
        return AgentResult(
            session_id=None,
            response_text="ok",
            events=[],
            media=[],
        )


class _FakeStorage:
    async def get_message_session(self, chat_id: str, reply_to_message_id: int):
        del chat_id, reply_to_message_id
        return None

    async def activate_session(self, chat_id: str, session_id: int):
        del chat_id, session_id
        return None

    async def get_session(self, chat_id: str):
        del chat_id
        return None

    async def upsert_session(self, chat_id: str, thread_id: str, provider: str, *, set_active: bool = True):
        del chat_id, thread_id, provider, set_active
        raise AssertionError("result.thread_id is None, should not upsert")


class _FakePromptBuilder:
    async def build(self, text: str, attachments: list, *, include_agents_instructions: bool = True) -> str:
        del include_agents_instructions
        del attachments
        return text


class _FakeProgressHandler:
    async def handle(self, chat_id: str, codex_event: dict, session_id=None, verbosity_override=None):
        del chat_id, codex_event, session_id, verbosity_override


class _FakeMessenger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send_message(self, chat_id: str, text: str):
        del chat_id
        self.messages.append(text)

    async def send_media(self, chat_id: str, media: list, session_id=None, thread_id=None):
        del chat_id, media, session_id, thread_id

    async def send_markdown(self, chat_id: str, text: str, **kwargs):
        del chat_id, kwargs
        self.messages.append(text)


class _FakeVerbosity:
    async def ensure(self, chat_id: str) -> None:
        del chat_id


class ExecutionPipelineTriggerProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_trigger_message_uses_requested_provider(self) -> None:
        agent = _FakeAgent()
        messenger = _FakeMessenger()
        pipeline = ExecutionPipeline(
            agent=agent,
            storage=_FakeStorage(),
            prompt_builder=_FakePromptBuilder(),
            progress_handler=_FakeProgressHandler(),
            messenger=messenger,
            verbosity=_FakeVerbosity(),
            transcriber=None,
        )

        await pipeline.handle(
            Event(
                type=EXECUTION_REQUESTED,
                payload={
                    "chat_id": "100",
                    "text": "run",
                    "source": "trigger",
                    "attachments": [],
                    "requested_provider": "claude",
                    "reply_to_message_id": None,
                    "verbosity_override": None,
                    "force_new_session": False,
                    "execution_mode": "background",
                },
                created_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(agent.last_provider, "claude")
        self.assertIn("ok", messenger.messages)

    async def test_trigger_message_invalid_provider_falls_back_to_trigger_profile_default(self) -> None:
        agent = _FakeAgent()
        messenger = _FakeMessenger()
        pipeline = ExecutionPipeline(
            agent=agent,
            storage=_FakeStorage(),
            prompt_builder=_FakePromptBuilder(),
            progress_handler=_FakeProgressHandler(),
            messenger=messenger,
            verbosity=_FakeVerbosity(),
            transcriber=None,
        )

        await pipeline.handle(
            Event(
                type=EXECUTION_REQUESTED,
                payload={
                    "chat_id": "100",
                    "text": "run",
                    "source": "trigger",
                    "attachments": [],
                    "requested_provider": "unknown-backend",
                    "reply_to_message_id": None,
                    "verbosity_override": None,
                    "force_new_session": False,
                    "execution_mode": "background",
                },
                created_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(agent.last_provider, "claude")


if __name__ == "__main__":
    unittest.main()
