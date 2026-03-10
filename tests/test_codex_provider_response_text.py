from __future__ import annotations

import asyncio
import unittest

from daimon.agent.codex_provider import CodexProvider, _extract_response_text
from daimon.config import AgentConfig


class CodexProviderResponseTextTest(unittest.TestCase):
    def test_prefer_done_text_over_delta_and_agent_message(self) -> None:
        events = [
            {"type": "response.output_text.delta", "delta": "最终"},
            {"type": "response.output_text.delta", "delta": "答案"},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "最终答案"},
            },
            {"type": "response.output_text.done", "text": "最终答案"},
        ]

        self.assertEqual(_extract_response_text(events), "最终答案")

    def test_fallback_to_delta_when_done_missing(self) -> None:
        events = [
            {"type": "response.output_text.delta", "delta": "第一段"},
            {"type": "response.output_text.delta", "delta": "第二段"},
        ]

        self.assertEqual(_extract_response_text(events), "第一段第二段")

    def test_fallback_to_agent_message_when_no_output_text(self) -> None:
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "仅有状态文本"},
            }
        ]

        self.assertEqual(_extract_response_text(events), "仅有状态文本")

    def test_use_last_agent_message_when_multiple_messages(self) -> None:
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "先读必需记忆文件。"},
            },
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "已核对会话必读内容。"},
            },
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "完成"},
            },
        ]

        self.assertEqual(_extract_response_text(events), "完成")

    def test_ignore_error_message_when_falling_back_to_agent_message(self) -> None:
        events = [
            {
                "type": "error",
                "message": (
                    "Reconnecting... 1/5 (stream disconnected before completion: "
                    "stream closed before response.completed)"
                ),
            },
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "好"},
            },
        ]

        self.assertEqual(_extract_response_text(events), "好")


class CodexProviderProgressTest(unittest.IsolatedAsyncioTestCase):
    async def test_done_event_does_not_emit_synthetic_agent_message(self) -> None:
        provider = CodexProvider(AgentConfig(workspace_dir=".", provider="codex"))
        stdout = asyncio.StreamReader()
        stdout.feed_data('{"type":"response.output_text.done","text":"最终答案"}\n'.encode())
        stdout.feed_eof()

        events: list[dict] = []
        progress_events: list[dict] = []

        async def progress_callback(event: dict) -> None:
            progress_events.append(event)

        await provider._read_stdout_with_callback(stdout, events, progress_callback)

        self.assertEqual(events, [{"type": "response.output_text.done", "text": "最终答案"}])
        self.assertEqual(progress_events, [{"type": "response.output_text.done", "text": "最终答案"}])


if __name__ == "__main__":
    unittest.main()
