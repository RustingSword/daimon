from __future__ import annotations

from daimon.execution.intent import ExecutionProfile
from daimon.pipeline.execution import (
    build_task_completion_message,
    build_task_start_message,
    build_trigger_start_message,
)

INTERACTIVE_MESSAGE_PROFILE = ExecutionProfile(
    name="interactive_message",
    allow_reply_session=True,
    allow_active_session=True,
    activate_reply_session=True,
    activate_on_start=False,
    activate_on_complete_policy="when_new",
    with_session_prefix=True,
    timeout_message="Codex 调用超时，请稍后再试。",
    failure_message_prefix="Codex 调用失败: ",
    corrupted_session_message="当前会话历史已损坏，请先使用 `/new` 创建新会话后再继续。",
)

TRIGGER_MESSAGE_PROFILE = ExecutionProfile(
    name="trigger_message",
    default_provider="claude",
    allow_reply_session=False,
    allow_active_session=False,
    activate_on_start=False,
    activate_on_complete_policy="never",
    with_session_prefix=False,
    timeout_message="Codex 调用超时，请稍后再试。",
    failure_message_prefix="Codex 调用失败: ",
    corrupted_session_message="当前会话历史已损坏，请先使用 `/new` 创建新会话后再继续。",
    start_message_factory=build_trigger_start_message,
)

QUEUED_TASK_PROFILE = ExecutionProfile(
    name="queued_task",
    reject_invalid_provider=True,
    invalid_provider_message="任务后端无效，仅支持 `codex`、`claude` 或 `lite`。",
    activate_on_start=True,
    activate_on_complete_policy="always",
    with_session_prefix=True,
    timeout_message="任务执行超时，请稍后再试。",
    failure_message_prefix="任务执行失败: ",
    corrupted_session_message="当前任务关联的会话历史已损坏，请使用 `/new` 创建新会话后重试。",
    start_message_factory=build_task_start_message,
    completion_message_factory=build_task_completion_message,
)

COMMAND_NEW_DIRECT_PROFILE = ExecutionProfile(
    name="command_new_direct",
    reject_invalid_provider=True,
    invalid_provider_message=(
        "后端无效，仅支持 `codex`、`claude` 或 `lite`。\n"
        "用法：`/new [-b codex|claude|lite] [任务]`"
    ),
    activate_on_start=True,
    activate_on_complete_policy="always",
    with_session_prefix=True,
    timeout_message="新会话任务执行超时，请稍后再试。",
    failure_message_prefix="新会话任务执行失败: ",
    corrupted_session_message="当前新会话历史已损坏，请重新使用 `/new` 创建会话后重试。",
    start_message_factory=build_task_start_message,
    completion_message_factory=build_task_completion_message,
)
