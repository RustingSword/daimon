from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

StartMessageFactory = Callable[[Any, str, str], str | None]
CompletionMessageFactory = Callable[[Any, str], str | None]


@dataclass(slots=True)
class ExecutionIntent:
    source: str
    chat_id: str
    text: str
    attachments: list[dict[str, Any]] = field(default_factory=list)
    requested_provider: str | None = None
    reply_to_message_id: int | None = None
    force_new_session: bool = False
    verbosity_override: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExecutionProfile:
    name: str
    default_provider: str | None = None
    reject_invalid_provider: bool = False
    invalid_provider_message: str | None = None
    allow_reply_session: bool = False
    allow_active_session: bool = False
    activate_reply_session: bool = False
    activate_on_start: bool = False
    activate_on_complete_policy: str = "when_new"
    with_session_prefix: bool = True
    include_agents_instructions: bool | None = None
    timeout_message: str = "任务执行超时，请稍后再试。"
    failure_message_prefix: str = "任务执行失败: "
    corrupted_session_message: str = "当前会话历史已损坏，请使用 `/new` 创建新会话。"
    start_message_factory: StartMessageFactory | None = None
    completion_message_factory: CompletionMessageFactory | None = None
