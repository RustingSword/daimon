from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from daimon.agent.runtime.events import NormalizedProviderEvent


@dataclass(slots=True)
class HookContext:
    provider: str
    current_prompt: str
    session_id: str | None
    attempt: int
    request_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class HookAction:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def emit_progress(cls, event: dict[str, Any]) -> HookAction:
        return cls(type="emit_progress", payload={"event": event})

    @classmethod
    def interrupt_current_run(cls) -> HookAction:
        return cls(type="interrupt_current_run")

    @classmethod
    def resume_with_prompt(cls, prompt: str) -> HookAction:
        return cls(type="resume_with_prompt", payload={"prompt": prompt})

    @classmethod
    def append_result_text(cls, text: str) -> HookAction:
        return cls(type="append_result_text", payload={"text": text})

    @classmethod
    def fail_run(cls, text: str) -> HookAction:
        return cls(type="fail_run", payload={"text": text})


class ProviderHook(Protocol):
    def on_event(self, event: NormalizedProviderEvent, context: HookContext) -> list[HookAction]: ...
