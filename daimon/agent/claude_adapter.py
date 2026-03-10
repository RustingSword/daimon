from __future__ import annotations

from typing import Any

from claude_agent_sdk.types import (
    AssistantMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from daimon.agent.runtime.events import NormalizedProviderEvent


class ClaudeCodexEventAdapter:
    def __init__(self, agent_message_max_chars: int = 200) -> None:
        self._agent_message_max_chars = agent_message_max_chars

    def extract_user_message_for_log(self, prompt: str) -> str:
        marker = "以下是本次用户输入："
        if marker in prompt:
            tail = prompt.rsplit(marker, maxsplit=1)[-1].strip()
            if tail:
                return tail
        memory_marker = "用户消息："
        if memory_marker in prompt:
            tail = prompt.rsplit(memory_marker, maxsplit=1)[-1].strip()
            if tail:
                return tail
        return prompt

    def compact_for_log(self, text: str, limit: int = 200) -> str:
        normalized = " ".join(str(text).split())
        if len(normalized) <= limit:
            return normalized
        return f"{normalized[:limit]}...<truncated>"

    def extract_session_id(self, message: Any) -> str | None:
        if isinstance(message, SystemMessage) and isinstance(message.data, dict):
            return message.data.get("session_id")
        if isinstance(message, StreamEvent) and message.session_id:
            return message.session_id
        if hasattr(message, "session_id") and message.session_id:
            return str(message.session_id)
        return None

    def assistant_text(self, message: AssistantMessage) -> str:
        parts = [block.text for block in message.content if isinstance(block, TextBlock) and block.text]
        return "".join(parts)

    def normalized_events(self, message: Any) -> list[NormalizedProviderEvent]:
        events: list[NormalizedProviderEvent] = []
        session_id = self.extract_session_id(message)

        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    events.append(
                        NormalizedProviderEvent(
                            type="tool_call",
                            provider="claude",
                            thread_id=session_id,
                            payload={
                                "tool_use_id": block.id,
                                "name": block.name,
                                "input": block.input if isinstance(block.input, dict) else {},
                            },
                            raw=message,
                        )
                    )
            return events

        if isinstance(message, UserMessage) and isinstance(message.content, list):
            for block in message.content:
                if isinstance(block, ToolResultBlock):
                    events.append(
                        NormalizedProviderEvent(
                            type="tool_result",
                            provider="claude",
                            thread_id=session_id,
                            payload={
                                "tool_use_id": block.tool_use_id,
                                "text": self._tool_result_text(block.content),
                                "is_error": bool(block.is_error),
                            },
                            raw=message,
                        )
                    )
            return events

        return events

    def message_to_dict(self, message: Any) -> dict[str, Any]:
        result = {"type": "unknown"}
        if hasattr(message, "__dict__"):
            result = {k: v for k, v in message.__dict__.items() if not k.startswith("_")}
        elif isinstance(message, dict):
            result = message
        if hasattr(message, "type"):
            result["type"] = message.type
        if hasattr(message, "subtype"):
            result["subtype"] = message.subtype
        return result

    def convert_to_codex_events(self, message: Any) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []

        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ThinkingBlock):
                    if block.thinking:
                        events.append(
                            {
                                "type": "item.completed",
                                "item": {"type": "reasoning", "text": block.thinking},
                            }
                        )
                    continue

                if isinstance(block, ToolUseBlock):
                    tool_event = self._convert_tool_use_to_codex_event(block.name, block.input)
                    if tool_event:
                        events.append(tool_event)
                    continue

                if isinstance(block, TextBlock) and block.text:
                    if self._should_emit_agent_message(block.text):
                        events.append(
                            {
                                "type": "item.completed",
                                "item": {"type": "agent_message", "text": block.text},
                            }
                        )
                    events.append({"type": "response.output_text.delta", "delta": block.text})
            return events

        if isinstance(message, SystemMessage):
            system_event = self._convert_dict_to_codex_event(message.data)
            if system_event:
                events.append(system_event)
            return events

        if isinstance(message, StreamEvent):
            return self._convert_stream_event_to_codex_events(message.event)

        sdk_event = self.message_to_dict(message)
        fallback_event = self._convert_dict_to_codex_event(sdk_event)
        if fallback_event:
            events.append(fallback_event)
        return events

    def _should_emit_agent_message(self, text: str) -> bool:
        stripped = text.strip()
        if not stripped:
            return False
        if len(stripped) > self._agent_message_max_chars:
            return False
        if stripped.startswith("```") or "```" in stripped:
            return False
        lines = stripped.splitlines()
        if len(lines) > 4:
            return False
        for line in lines:
            candidate = line.lstrip()
            if not candidate:
                continue
            if candidate.startswith("#"):
                return False
            if candidate.startswith(("- ", "* ")):
                return False
            if candidate[0].isdigit():
                idx = 0
                while idx < len(candidate) and candidate[idx].isdigit():
                    idx += 1
                if idx < len(candidate) and candidate[idx] in {".", ")", "、"}:
                    return False
        return True

    def _convert_stream_event_to_codex_events(self, stream_event: dict[str, Any]) -> list[dict[str, Any]]:
        if not isinstance(stream_event, dict):
            return []

        event_type = stream_event.get("type")
        if event_type == "content_block_start":
            block = stream_event.get("content_block")
            if isinstance(block, dict):
                return self._convert_content_block_to_codex_events(block)

        if event_type == "content_block_delta":
            delta = stream_event.get("delta")
            if isinstance(delta, dict):
                delta_type = delta.get("type")
                if delta_type == "thinking_delta":
                    thinking = delta.get("thinking") or ""
                    if thinking:
                        return [
                            {
                                "type": "item.completed",
                                "item": {"type": "reasoning", "text": thinking},
                            }
                        ]
                if delta_type == "text_delta":
                    text = delta.get("text") or ""
                    if text:
                        return [{"type": "response.output_text.delta", "delta": text}]

        return []

    def _convert_content_block_to_codex_events(self, block: dict[str, Any]) -> list[dict[str, Any]]:
        block_type = block.get("type")
        if block_type == "thinking":
            thinking = block.get("thinking") or ""
            if thinking:
                return [
                    {
                        "type": "item.completed",
                        "item": {"type": "reasoning", "text": thinking},
                    }
                ]
            return []

        if block_type == "tool_use":
            tool_name = block.get("name", "")
            tool_input = block.get("input", {})
            if isinstance(tool_input, dict):
                event = self._convert_tool_use_to_codex_event(tool_name, tool_input)
                return [event] if event else []
            return []

        if block_type == "text":
            text = block.get("text") or ""
            if text:
                return [{"type": "response.output_text.delta", "delta": text}]

        return []

    def _convert_tool_use_to_codex_event(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
    ) -> dict[str, Any] | None:
        normalized_name = str(tool_name).lower()
        if normalized_name == "bash":
            return {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": tool_input.get("command", ""),
                },
            }
        if normalized_name in {"write", "edit"}:
            return {
                "type": "item.completed",
                "item": {
                    "type": "file_change",
                    "path": tool_input.get("file_path", tool_input.get("path", "")),
                },
            }
        return {
            "type": "item.completed",
            "item": {
                "type": "tool_use",
                "name": normalized_name,
                "input": tool_input,
            },
        }

    def _convert_dict_to_codex_event(self, sdk_event: dict[str, Any]) -> dict[str, Any] | None:
        event_type = sdk_event.get("type")
        subtype = sdk_event.get("subtype")
        if event_type == "tool_use" or (event_type == "system" and subtype == "tool_use"):
            tool_name = str(sdk_event.get("name", ""))
            tool_input = sdk_event.get("input", {})
            if isinstance(tool_input, dict):
                return self._convert_tool_use_to_codex_event(tool_name, tool_input)
            return None
        if event_type == "text" or (event_type == "content" and "text" in sdk_event):
            text = sdk_event.get("text", "")
            if text:
                return {
                    "type": "response.output_text.delta",
                    "delta": text,
                }
        if event_type == "thinking" or subtype == "thinking":
            return {
                "type": "item.completed",
                "item": {
                    "type": "reasoning",
                    "text": sdk_event.get("content", sdk_event.get("text", "")),
                },
            }
        return None

    def _tool_result_text(self, content: str | list[dict[str, Any]] | None) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict):
                    text = item.get("text") or item.get("content")
                    if isinstance(text, str):
                        parts.append(text)
            return "\n".join(parts)
        return ""
