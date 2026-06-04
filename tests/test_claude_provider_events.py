from __future__ import annotations

import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from daimon.agent.claude_provider import ClaudeAgentProvider
from daimon.config import AgentConfig


class ClaudeProviderEventMappingTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.provider = ClaudeAgentProvider(
            AgentConfig(
                workspace_dir=self._tmpdir.name,
                provider="claude",
            )
        )

    def test_convert_assistant_blocks_to_codex_events(self) -> None:
        message = AssistantMessage(
            content=[
                ThinkingBlock(thinking="先思考", signature="sig"),
                ToolUseBlock(id="tool_1", name="Bash", input={"command": "ls -la"}),
                TextBlock(text="最终文本"),
            ],
            model="claude-test",
        )

        events = self.provider._convert_to_codex_events(message)

        self.assertEqual(events[0]["item"]["type"], "reasoning")
        self.assertEqual(events[0]["item"]["text"], "先思考")
        self.assertEqual(events[1]["item"]["type"], "command_execution")
        self.assertEqual(events[1]["item"]["command"], "ls -la")
        self.assertEqual(events[2]["item"]["type"], "agent_message")
        self.assertEqual(events[2]["item"]["text"], "最终文本")
        self.assertEqual(events[3], {"type": "response.output_text.delta", "delta": "最终文本"})

    def test_convert_short_multiline_text_block_to_agent_message(self) -> None:
        message = AssistantMessage(
            content=[TextBlock(text="第一段。\n\n第二段。")],
            model="claude-test",
        )

        events = self.provider._convert_to_codex_events(message)

        self.assertEqual(events[0]["type"], "item.completed")
        self.assertEqual(events[0]["item"]["type"], "agent_message")
        self.assertEqual(events[0]["item"]["text"], "第一段。\n\n第二段。")
        self.assertEqual(events[1], {"type": "response.output_text.delta", "delta": "第一段。\n\n第二段。"})

    def test_do_not_convert_bulleted_text_to_agent_message(self) -> None:
        message = AssistantMessage(
            content=[TextBlock(text="- a\n- b")],
            model="claude-test",
        )

        events = self.provider._convert_to_codex_events(message)

        self.assertEqual(events, [{"type": "response.output_text.delta", "delta": "- a\n- b"}])

    def test_convert_write_tool_to_file_change(self) -> None:
        message = AssistantMessage(
            content=[
                ToolUseBlock(
                    id="tool_2",
                    name="Write",
                    input={"file_path": "/tmp/report.md"},
                )
            ],
            model="claude-test",
        )

        events = self.provider._convert_to_codex_events(message)

        self.assertEqual(
            events,
            [
                {
                    "type": "item.completed",
                    "item": {"type": "file_change", "path": "/tmp/report.md"},
                }
            ],
        )


class _FakeSDKClient:
    """Fake ClaudeSDKClient that yields pre-configured messages."""

    def __init__(self, messages: list[object]) -> None:
        self._messages = list(messages)
        self._steer_queries: list[str] = []
        self.connected = False
        self.disconnected = False
        self.interrupted = False

    async def connect(self, prompt=None) -> None:
        self.connected = True
        self._initial_prompt = prompt

    async def receive_messages(self):
        for msg in self._messages:
            yield msg

    async def query(self, prompt: str, session_id: str = "default") -> None:
        self._steer_queries.append(prompt)

    async def interrupt(self) -> None:
        self.interrupted = True

    async def disconnect(self) -> None:
        self.disconnected = True


class _FakeSDKClientMultiTurn:
    """Fake ClaudeSDKClient that appends extra messages when steer is injected."""

    def __init__(self, initial_messages: list[object], steer_messages: list[object]) -> None:
        self._pending = list(initial_messages)
        self._steer_messages = list(steer_messages)
        self._steer_queries: list[str] = []
        self.connected = False
        self.disconnected = False

    async def connect(self, prompt=None) -> None:
        self.connected = True

    async def receive_messages(self):
        while self._pending:
            msg = self._pending.pop(0)
            yield msg
            # After yielding, check if steer was injected and there are steer messages to add
            if self._steer_queries and self._steer_messages:
                self._steer_queries.pop(0)
                self._pending.extend(self._steer_messages)
                self._steer_messages = []

    async def query(self, prompt: str, session_id: str = "default") -> None:
        self._steer_queries.append(prompt)

    async def interrupt(self) -> None:
        pass

    async def disconnect(self) -> None:
        self.disconnected = True


class _FakeSDKClientBatched:
    def __init__(self, turns: list[list[object]]) -> None:
        self._turns = [list(turn) for turn in turns]
        self._query_index = -1
        self.connected = False
        self.disconnected = False
        self.queries: list[tuple[str, str]] = []

    async def connect(self, prompt=None) -> None:
        self.connected = True
        self._initial_prompt = prompt

    async def receive_messages(self):
        if self._query_index < 0:
            return
        for msg in self._turns[self._query_index]:
            yield msg

    async def query(self, prompt: str, session_id: str = "default") -> None:
        self._query_index += 1
        self.queries.append((prompt, session_id))

    async def interrupt(self) -> None:
        return None

    async def disconnect(self) -> None:
        self.disconnected = True


class _FakeSDKClientHangingAfterMessages:
    """Fake ClaudeSDKClient that yields messages and then hangs without ResultMessage."""

    def __init__(self, messages: list[object]) -> None:
        self._messages = list(messages)
        self.connected = False
        self.disconnected = False

    async def connect(self, prompt=None) -> None:
        self.connected = True

    async def receive_messages(self):
        for msg in self._messages:
            yield msg
        await asyncio.Event().wait()

    async def query(self, prompt: str, session_id: str = "default") -> None:
        return None

    async def interrupt(self) -> None:
        return None

    async def disconnect(self) -> None:
        self.disconnected = True


class ClaudeProviderRunTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_emits_reasoning_progress_and_uses_result_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            messages = [
                SystemMessage(subtype="init", data={"type": "system", "subtype": "init"}),
                AssistantMessage(
                    content=[ThinkingBlock(thinking="内部思考", signature="sig")],
                    model="claude-test",
                ),
                AssistantMessage(content=[TextBlock(text="中间文本")], model="claude-test"),
                ResultMessage(
                    subtype="success",
                    duration_ms=1,
                    duration_api_ms=1,
                    is_error=False,
                    num_turns=1,
                    session_id="session_123",
                    result="最终答案",
                ),
            ]

            fake_client = _FakeSDKClient(messages)
            progress_events: list[dict] = []

            async def progress_callback(event: dict) -> None:
                progress_events.append(event)

            with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                result = await provider.run("test prompt", progress_callback=progress_callback)

            self.assertEqual(result.response_text, "最终答案")
            self.assertEqual(result.session_id, "session_123")
            self.assertTrue(fake_client.connected)
            self.assertTrue(fake_client.disconnected)
            self.assertTrue(
                any(
                    event.get("type") == "item.completed"
                    and event.get("item", {}).get("type") == "reasoning"
                    and event.get("item", {}).get("text") == "内部思考"
                    for event in progress_events
                )
            )
            self.assertTrue(
                any(
                    event.get("type") == "item.completed"
                    and event.get("item", {}).get("type") == "agent_message"
                    and event.get("item", {}).get("text") == "中间文本"
                    for event in progress_events
                )
            )

    async def test_run_without_real_session_id_keeps_session_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            messages = [
                AssistantMessage(content=[TextBlock(text="中间文本")], model="claude-test"),
                ResultMessage(
                    subtype="success",
                    duration_ms=1,
                    duration_api_ms=1,
                    is_error=False,
                    num_turns=1,
                    session_id=None,
                    result="最终答案",
                ),
            ]

            fake_client = _FakeSDKClient(messages)
            progress_events: list[dict] = []

            async def progress_callback(event: dict) -> None:
                progress_events.append(event)

            with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                result = await provider.run("test prompt", progress_callback=progress_callback)

            self.assertEqual(result.response_text, "最终答案")
            self.assertIsNone(result.session_id)
            self.assertFalse(any(event.get("type") == "thread.started" for event in progress_events))

    async def test_run_completes_when_final_assistant_text_is_not_followed_by_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            messages = [
                SystemMessage(subtype="init", data={"type": "system", "subtype": "init", "session_id": "session_123"}),
                AssistantMessage(content=[TextBlock(text="最终文本")], model="claude-test"),
            ]
            fake_client = _FakeSDKClientHangingAfterMessages(messages)

            with patch("daimon.agent.runtime.claude.FINAL_ASSISTANT_RESULT_GRACE_SECONDS", 0.01):
                with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                    result = await asyncio.wait_for(provider.run("test prompt"), timeout=1.0)

            self.assertEqual(result.response_text, "最终文本")
            self.assertEqual(result.session_id, "session_123")
            self.assertTrue(fake_client.connected)
            self.assertTrue(fake_client.disconnected)

    async def test_run_detects_tool_parameter_loop_and_steers(self) -> None:
        """Tool parameter loop hook now injects steer via client.query() instead of restarting."""
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            progress_events: list[dict] = []

            async def progress_callback(event: dict) -> None:
                progress_events.append(event)

            error_text = (
                "InputValidationError: Write failed due to the following issues:\n"
                "The required parameter `file_path` is missing\n"
                "The required parameter `content` is missing"
            )

            # First turn: tool parameter errors trigger steer
            initial_messages = [
                SystemMessage(subtype="init", data={"session_id": "session_123"}),
                AssistantMessage(
                    content=[ToolUseBlock(id="tool_1", name="Write", input={})],
                    model="claude-test",
                ),
                UserMessage(content=[ToolResultBlock(tool_use_id="tool_1", content=error_text, is_error=True)]),
                AssistantMessage(
                    content=[ToolUseBlock(id="tool_2", name="Write", input={})],
                    model="claude-test",
                ),
                UserMessage(content=[ToolResultBlock(tool_use_id="tool_2", content=error_text, is_error=True)]),
                AssistantMessage(
                    content=[ToolUseBlock(id="tool_3", name="Write", input={})],
                    model="claude-test",
                ),
                UserMessage(content=[ToolResultBlock(tool_use_id="tool_3", content=error_text, is_error=True)]),
            ]

            # After steer injection, Claude recovers
            steer_messages = [
                AssistantMessage(content=[TextBlock(text="我来修正参数")], model="claude-test"),
                ResultMessage(
                    subtype="success",
                    duration_ms=1,
                    duration_api_ms=1,
                    is_error=False,
                    num_turns=1,
                    session_id="session_123",
                    result="恢复后完成",
                ),
            ]

            fake_client = _FakeSDKClientMultiTurn(initial_messages, steer_messages)

            with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                result = await provider.run("test prompt", progress_callback=progress_callback)

            self.assertEqual(result.response_text, "恢复后完成")
            self.assertEqual(result.session_id, "session_123")
            self.assertTrue(fake_client.connected)
            self.assertTrue(fake_client.disconnected)
            self.assertEqual(
                sum(1 for event in progress_events if event.get("type") == "thread.started"),
                1,
            )
            self.assertTrue(
                any(
                    event.get("type") == "item.completed"
                    and event.get("item", {}).get("type") == "agent_message"
                    and "死循环" in event.get("item", {}).get("text", "")
                    for event in progress_events
                )
            )

    async def test_warm_session_creates_fresh_client_each_time(self) -> None:
        """warm_session=True no longer caches; each call creates a new client."""
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )
            fake_client_1 = _FakeSDKClient(
                [
                    ResultMessage(
                        subtype="success",
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=False,
                        num_turns=1,
                        session_id="session_123",
                        result="第一次完成",
                    )
                ]
            )
            fake_client_2 = _FakeSDKClient(
                [
                    ResultMessage(
                        subtype="success",
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=False,
                        num_turns=1,
                        session_id="session_123",
                        result="第二次完成",
                    )
                ]
            )

            with patch(
                "daimon.agent.runtime.claude.ClaudeSDKClient",
                side_effect=[fake_client_1, fake_client_2],
            ) as mocked_client:
                first = await provider.run("first", warm_session=True)
                second = await provider.run("second", session_id="session_123", warm_session=True)
                self.assertEqual(mocked_client.call_count, 2)

            self.assertEqual(first.response_text, "第一次完成")
            self.assertEqual(second.response_text, "第二次完成")
            self.assertTrue(fake_client_1.disconnected)
            self.assertTrue(fake_client_2.disconnected)

    async def test_cold_run_does_not_reuse_client_even_for_same_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )
            fake_client_1 = _FakeSDKClientBatched(
                [[
                    ResultMessage(
                        subtype="success",
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=False,
                        num_turns=1,
                        session_id="session_123",
                        result="第一次完成",
                    )
                ]]
            )
            fake_client_2 = _FakeSDKClientBatched(
                [[
                    ResultMessage(
                        subtype="success",
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=False,
                        num_turns=1,
                        session_id="session_123",
                        result="第二次完成",
                    )
                ]]
            )

            with patch(
                "daimon.agent.runtime.claude.ClaudeSDKClient",
                side_effect=[fake_client_1, fake_client_2],
            ) as mocked_client:
                await provider.run("first", warm_session=False)
                result = await provider.run("second", session_id="session_123", warm_session=False)
                self.assertEqual(mocked_client.call_count, 2)

            self.assertEqual(result.response_text, "第二次完成")
            self.assertTrue(fake_client_1.disconnected)
            self.assertTrue(fake_client_2.disconnected)


class ClaudeProviderCleanupTest(unittest.IsolatedAsyncioTestCase):
    async def test_connect_failure_still_disconnects_client(self) -> None:
        """If connect() raises after subprocess starts, close() must still disconnect."""
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            fake_client = _FakeSDKClient([])
            fake_client.connect = AsyncMock(side_effect=RuntimeError("initialize timeout"))

            with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                result = await provider.run("test prompt")

            self.assertIn("Error", result.response_text)
            self.assertTrue(fake_client.disconnected)

    async def test_close_does_not_hang_when_disconnect_is_slow(self) -> None:
        """close() should not block forever if client.disconnect() hangs."""
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            async def slow_disconnect():
                await asyncio.sleep(999)

            fake_client = _FakeSDKClient(
                [
                    ResultMessage(
                        subtype="success",
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=False,
                        num_turns=1,
                        session_id="session_123",
                        result="完成",
                    )
                ]
            )
            fake_client.disconnect = slow_disconnect

            with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                await provider.run("test prompt")

            # close() should complete within a reasonable time, not hang forever
            await asyncio.wait_for(provider.close(), timeout=5.0)


    async def test_transport_closed_even_when_disconnect_raises(self) -> None:
        """If disconnect() raises, transport.close() must still be called."""
        with tempfile.TemporaryDirectory() as tmpdir:
            provider = ClaudeAgentProvider(
                AgentConfig(
                    workspace_dir=tmpdir,
                    provider="claude",
                )
            )

            fake_transport = MagicMock()
            fake_transport.close = AsyncMock()

            fake_client = _FakeSDKClient(
                [
                    ResultMessage(
                        subtype="success",
                        duration_ms=1,
                        duration_api_ms=1,
                        is_error=False,
                        num_turns=1,
                        session_id="session_123",
                        result="完成",
                    )
                ]
            )
            fake_client.disconnect = AsyncMock(side_effect=RuntimeError("ExceptionGroup from __aexit__"))
            fake_client._transport = fake_transport

            with patch("daimon.agent.runtime.claude.ClaudeSDKClient", return_value=fake_client):
                await provider.run("test prompt")

            # Transport must be closed even though disconnect() raised
            fake_transport.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
