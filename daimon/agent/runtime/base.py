from __future__ import annotations

from typing import Any

from daimon.agent.runtime.events import NormalizedProviderEvent


def normalize_codex_like_event(provider: str, event: dict[str, Any]) -> list[NormalizedProviderEvent]:
    normalized: list[NormalizedProviderEvent] = []
    event_type = event.get("type")

    if event_type == "thread.started":
        normalized.append(
            NormalizedProviderEvent(
                type="thread_started",
                provider=provider,
                thread_id=_string_or_none(event.get("thread_id")),
                payload=dict(event),
                raw=event,
            )
        )
        return normalized

    if event_type == "thread.updated":
        normalized.append(
            NormalizedProviderEvent(
                type="thread_updated",
                provider=provider,
                thread_id=_string_or_none(event.get("new_thread_id") or event.get("thread_id")),
                payload=dict(event),
                raw=event,
            )
        )
        return normalized

    if event_type == "response.output_text.delta":
        normalized.append(
            NormalizedProviderEvent(
                type="text_delta",
                provider=provider,
                payload={"text": _string_or_empty(event.get("delta"))},
                raw=event,
            )
        )
        return normalized

    if event_type == "response.output_text.done":
        normalized.append(
            NormalizedProviderEvent(
                type="final_result",
                provider=provider,
                payload={"text": _string_or_empty(event.get("text"))},
                raw=event,
            )
        )
        return normalized

    if event_type == "error":
        normalized.append(
            NormalizedProviderEvent(
                type="error",
                provider=provider,
                payload=dict(event),
                raw=event,
            )
        )
        return normalized

    if event_type != "item.completed":
        return normalized

    item = event.get("item") or {}
    if not isinstance(item, dict):
        return normalized

    item_type = item.get("type")
    if item_type == "tool_use":
        normalized.append(
            NormalizedProviderEvent(
                type="tool_call",
                provider=provider,
                payload={
                    "name": _string_or_empty(item.get("name")),
                    "input": item.get("input") if isinstance(item.get("input"), dict) else {},
                },
                raw=event,
            )
        )
    elif item_type == "command_execution":
        normalized.append(
            NormalizedProviderEvent(
                type="command_execution",
                provider=provider,
                payload={"command": _string_or_empty(item.get("command"))},
                raw=event,
            )
        )
    elif item_type == "file_change":
        normalized.append(
            NormalizedProviderEvent(
                type="file_change",
                provider=provider,
                payload={"path": _string_or_empty(item.get("path"))},
                raw=event,
            )
        )
    elif item_type == "agent_message":
        normalized.append(
            NormalizedProviderEvent(
                type="agent_message",
                provider=provider,
                payload={"text": _string_or_empty(item.get("text"))},
                raw=event,
            )
        )
    elif item_type == "reasoning":
        normalized.append(
            NormalizedProviderEvent(
                type="reasoning",
                provider=provider,
                payload={"text": _string_or_empty(item.get("text"))},
                raw=event,
            )
        )
    return normalized


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _string_or_empty(value: Any) -> str:
    if value is None:
        return ""
    return str(value)
