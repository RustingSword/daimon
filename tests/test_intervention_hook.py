import asyncio
import time
import pytest
from unittest.mock import Mock
from daimon.agent.hooks.intervention import InterventionHook
from daimon.agent.runtime import HookContext
from daimon.agent.runtime.events import NormalizedProviderEvent
from daimon.execution.task_registry import TaskRegistry, InterventionAction


@pytest.mark.asyncio
async def test_hook_checks_queue_with_throttling():
    registry = TaskRegistry()
    task = await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    hook = InterventionHook("task-123", registry, check_interval=0.1)

    # Create mock event and context
    event = NormalizedProviderEvent(type="test", provider="lite", payload={})
    context = HookContext(provider="lite", current_prompt="test prompt", session_id="session-789", attempt=1)

    # First check should work
    actions = hook.on_event(event, context)
    assert actions == []

    # Immediate second check should be throttled
    actions = hook.on_event(event, context)
    assert actions == []

    # After interval, should check again
    time.sleep(0.15)
    actions = hook.on_event(event, context)
    assert actions == []


@pytest.mark.asyncio
async def test_hook_returns_fail_run_for_cancel():
    registry = TaskRegistry()
    task = await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )
    # Send cancel intervention
    await registry.send_intervention(
        "task-123",
        action=InterventionAction.CANCEL,
        response="Task cancelled",
    )

    hook = InterventionHook("task-123", registry, check_interval=0.0)
    event = NormalizedProviderEvent(type="test", provider="lite", payload={})
    context = HookContext(provider="lite", current_prompt="test prompt", session_id="session-789", attempt=1)

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "fail_run"
    assert actions[0].payload["text"] == "Task cancelled"


@pytest.mark.asyncio
async def test_hook_returns_resume_with_prompt_for_steer_lite():
    registry = TaskRegistry()
    task = await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    # Send steer intervention
    await registry.send_intervention(
        "task-123",
        action=InterventionAction.STEER,
        message="Change to JavaScript",
    )

    hook = InterventionHook("task-123", registry, check_interval=0.0)
    event = NormalizedProviderEvent(type="test", provider="lite", payload={})
    context = HookContext(provider="lite", current_prompt="test prompt", session_id="session-789", attempt=1)

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "resume_with_prompt"
    assert "[用户干预] Change to JavaScript" in actions[0].payload["prompt"]


@pytest.mark.asyncio
async def test_hook_returns_fail_run_for_steer_codex():
    registry = TaskRegistry()
    task = await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="codex",
        description="Test task",
    )

    # Send steer intervention
    await registry.send_intervention(
        "task-123",
        action=InterventionAction.STEER,
        message="Only check README",
    )

    hook = InterventionHook("task-123", registry, check_interval=0.0)
    event = NormalizedProviderEvent(type="test", provider="codex", payload={})
    context = HookContext(provider="codex", current_prompt="test prompt", session_id="session-789", attempt=1)

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "fail_run"
    assert "Codex 不支持实时干预" in actions[0].payload["text"]
