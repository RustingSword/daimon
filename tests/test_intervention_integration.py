import asyncio
import pytest
from daimon.execution import TaskRegistry, MessageRouter
from daimon.agent.hooks import InterventionHook


@pytest.mark.asyncio
async def test_end_to_end_cancel_flow():
    """Test complete cancel flow from message to hook"""
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register task
    task = await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    # Route cancel message
    message_type, task_id, _ = await router.route_message(
        chat_id="chat-456",
        text="/cancel",
    )

    assert message_type == "intervention"

    # Hook should detect intervention
    hook = InterventionHook("task-123", registry, check_interval=0.0)
    from daimon.agent.runtime import HookContext
    from daimon.agent.runtime.events import NormalizedProviderEvent

    event = NormalizedProviderEvent(type="test", provider="lite")
    context = HookContext(
        provider="lite",
        current_prompt="Test prompt",
        session_id="session-789",
        attempt=1,
    )

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "fail_run"


@pytest.mark.asyncio
async def test_end_to_end_steer_flow():
    """Test complete steer flow from message to hook"""
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register task
    task = await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    # Route steer message
    message_type, task_id, _ = await router.route_message(
        chat_id="chat-456",
        text="Change to JavaScript",
    )

    assert message_type == "intervention"

    # Hook should detect intervention
    hook = InterventionHook("task-123", registry, check_interval=0.0)
    from daimon.agent.runtime import HookContext
    from daimon.agent.runtime.events import NormalizedProviderEvent

    event = NormalizedProviderEvent(type="test", provider="lite")
    context = HookContext(
        provider="lite",
        current_prompt="Test prompt",
        session_id="session-789",
        attempt=1,
    )

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "resume_with_prompt"
    assert "Change to JavaScript" in actions[0].payload["prompt"]
