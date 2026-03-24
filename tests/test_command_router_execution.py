from __future__ import annotations

import unittest
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from daimon.event_bus import Event
from daimon.events import EXECUTION_REQUESTED, MAINTENANCE_REQUESTED
from daimon.handlers.command_router import CommandRouter
from daimon.pipeline.execution import ExecutionRequest
from daimon.provider_switch import ProviderProfile, ProviderSwitchConfig, write_switch_config
from daimon.tasks import TaskStatusSnapshot, WorkerSnapshot


class _FakeMessenger:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, dict]] = []

    async def send_markdown(self, chat_id: str, text: str, **kwargs):
        self.messages.append((chat_id, text, kwargs))

    async def send_message(self, chat_id: str, text: str, **kwargs):
        self.messages.append((chat_id, text, kwargs))


@dataclass(slots=True)
class _SessionRecord:
    session_id: int
    thread_id: str
    provider: str


class _FakeStorage:
    def __init__(self) -> None:
        self.cleared: list[str] = []
        self.session: _SessionRecord | None = None

    async def clear_session(self, chat_id: str) -> None:
        self.cleared.append(chat_id)

    async def get_session(self, chat_id: str):
        del chat_id
        return self.session


class _FakeAgent:
    def __init__(self) -> None:
        self.default_provider = "codex"

    def resolve_provider(self, provider: str | None) -> str:
        value = (provider or self.default_provider).strip().lower()
        if value not in {"codex", "claude", "lite"}:
            raise ValueError("invalid provider")
        return value

    def set_default_provider(self, provider: str) -> str:
        self.default_provider = self.resolve_provider(provider)
        return self.default_provider


class _FakeMemory:
    pass


class _FakeVerbosity:
    async def ensure(self, chat_id: str) -> None:
        del chat_id


@dataclass
class _RecordedRequest:
    request: ExecutionRequest


class _FakeExecutionRunner:
    def __init__(self) -> None:
        self.requests: list[ExecutionRequest] = []

    async def execute(self, request: ExecutionRequest) -> bool:
        self.requests.append(request)
        return True


class _FakeTaskStatusProvider:
    async def snapshot(self) -> TaskStatusSnapshot:
        return TaskStatusSnapshot(
            workers=[
                WorkerSnapshot(name="interactive-worker", pending=1, active=[]),
            ],
            runtimes=[],
        )


class CommandRouterExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def test_handle_unknown_stop_command_reports_unknown(self) -> None:
        messenger = _FakeMessenger()
        router = CommandRouter(
            messenger,
            _FakeStorage(),
            _FakeAgent(),
            _FakeMemory(),
            "/tmp/workspace",
            None,
            _FakeVerbosity(),
        )

        await router.handle(
            Event(
                type="TELEGRAM_COMMAND",
                payload={"chat_id": "100", "command": "stop", "args": []},
                created_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(len(messenger.messages), 1)
        self.assertEqual(messenger.messages[0][1], "未知命令: `stop`")

    async def test_cmd_new_without_queue_delegates_to_execution_runner(self) -> None:
        messenger = _FakeMessenger()
        storage = _FakeStorage()
        runner = _FakeExecutionRunner()
        router = CommandRouter(
            messenger,
            storage,
            _FakeAgent(),
            _FakeMemory(),
            "/tmp/workspace",
            None,
            _FakeVerbosity(),
            None,
            None,
            runner,
        )

        await router._cmd_new("100", ["-b", "claude", "整理代码"])

        self.assertEqual(storage.cleared, ["100"])
        self.assertEqual(len(runner.requests), 1)
        request = runner.requests[0]
        self.assertEqual(request.chat_id, "100")
        self.assertEqual(request.text, "整理代码")
        self.assertEqual(request.provider_candidates, ("claude",))
        self.assertEqual(request.requested_provider, "claude")
        self.assertTrue(request.activate_on_start)
        self.assertTrue(request.activate_on_complete)
        self.assertEqual(messenger.messages, [])

    async def test_cmd_new_with_queue_enqueues_execution_requested(self) -> None:
        messenger = _FakeMessenger()
        storage = _FakeStorage()
        queued_events = []

        async def enqueue_task(event):
            queued_events.append(event)

        router = CommandRouter(
            messenger,
            storage,
            _FakeAgent(),
            _FakeMemory(),
            "/tmp/workspace",
            None,
            _FakeVerbosity(),
            enqueue_task,
        )

        await router._cmd_new("100", ["-b", "claude", "整理代码"])

        self.assertEqual(storage.cleared, ["100"])
        self.assertEqual(len(queued_events), 1)
        event = queued_events[0]
        self.assertEqual(event.type, EXECUTION_REQUESTED)
        self.assertEqual(event.payload["source"], "task")
        self.assertEqual(event.payload["execution_mode"], "background")
        self.assertTrue(event.payload["force_new_session"])
        self.assertEqual(event.payload["requested_provider"], "claude")
        self.assertTrue(any("任务已进入队列" in text for _chat_id, text, _kwargs in messenger.messages))

    async def test_cmd_compact_with_queue_enqueues_maintenance_requested(self) -> None:
        messenger = _FakeMessenger()
        storage = _FakeStorage()
        storage.session = _SessionRecord(session_id=12, thread_id="thread-1", provider="claude")
        queued_events = []

        async def enqueue_maintenance(event):
            queued_events.append(event)

        router = CommandRouter(
            messenger,
            storage,
            _FakeAgent(),
            _FakeMemory(),
            "/tmp/workspace",
            None,
            _FakeVerbosity(),
            None,
            None,
            None,
            None,
            enqueue_maintenance=enqueue_maintenance,
        )

        await router._cmd_compact("100", [])

        self.assertEqual(storage.cleared, ["100"])
        self.assertEqual(len(queued_events), 1)
        event = queued_events[0]
        self.assertEqual(event.type, MAINTENANCE_REQUESTED)
        self.assertEqual(event.payload["action"], "compact")
        self.assertEqual(event.payload["thread_id"], "thread-1")
        self.assertEqual(event.payload["provider"], "claude")
        self.assertTrue(any("会话压缩已进入队列" in text for _chat_id, text, _kwargs in messenger.messages))

    async def test_cmd_tasks_shows_queue_status(self) -> None:
        messenger = _FakeMessenger()
        router = CommandRouter(
            messenger,
            _FakeStorage(),
            _FakeAgent(),
            _FakeMemory(),
            "/tmp/workspace",
            None,
            _FakeVerbosity(),
            None,
            _FakeTaskStatusProvider(),
        )

        await router._cmd_tasks("100", [])

        self.assertEqual(len(messenger.messages), 1)
        text = messenger.messages[0][1]
        self.assertIn("任务队列", text)
        self.assertIn("总计：Pending 1 / Active 0", text)

    async def test_cmd_switch_updates_files_and_refreshes_default_provider(self) -> None:
        messenger = _FakeMessenger()
        storage = _FakeStorage()
        agent = _FakeAgent()
        with TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            workspace_dir = tmp_path / "workspace"
            workspace_dir.mkdir()
            dotenv_path = workspace_dir / ".env"
            dotenv_path.write_text("AGENT_PROVIDER=codex\n", encoding="utf-8")

            settings_path = tmp_path / "settings.json"
            settings_path.write_text(
                '{"env":{"ANTHROPIC_AUTH_TOKEN":"old-token","ANTHROPIC_BASE_URL":"https://old.example.com"}}\n',
                encoding="utf-8",
            )

            profiles_path = tmp_path / "provider-switch.json"
            write_switch_config(
                profiles_path,
                ProviderSwitchConfig(
                    active=None,
                    providers={
                        "mirror": ProviderProfile(
                            name="mirror",
                            settings_env={
                                "ANTHROPIC_AUTH_TOKEN": "new-token",
                                "ANTHROPIC_BASE_URL": "https://mirror.example.com",
                            },
                            dotenv_env={
                                "AGENT_PROVIDER": "claude",
                                "ANTHROPIC_API_KEY": "new-token",
                                "ANTHROPIC_BASE_URL": "https://mirror.example.com",
                            },
                        )
                    },
                ),
            )

            router = CommandRouter(
                messenger,
                storage,
                agent,
                _FakeMemory(),
                str(workspace_dir),
                None,
                _FakeVerbosity(),
                provider_switch_profiles_path=profiles_path,
                provider_switch_settings_path=settings_path,
            )

            await router._cmd_switch("100", ["mirror"])

            settings_text = settings_path.read_text(encoding="utf-8")
            dotenv_text = dotenv_path.read_text(encoding="utf-8")
            self.assertIn("new-token", settings_text)
            self.assertIn("https://mirror.example.com", settings_text)
            self.assertIn("_ANTHROPIC_AUTH_TOKEN", settings_text)
            self.assertIn("AGENT_PROVIDER=claude", dotenv_text)
            self.assertIn("ANTHROPIC_API_KEY=new-token", dotenv_text)
            self.assertEqual(agent.default_provider, "claude")
            self.assertTrue(any("已切换 provider" in text for _chat_id, text, _kwargs in messenger.messages))


if __name__ == "__main__":
    unittest.main()
