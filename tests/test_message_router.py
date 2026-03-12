import asyncio

import pytest

from daimon.execution.message_router import MessageRouter
from daimon.execution.task_registry import InterventionAction, TaskRegistry


@pytest.mark.asyncio
async def test_route_new_task_when_no_running_task():
    registry = TaskRegistry()
    router = MessageRouter(registry)

    message_type, task_id, extra = await router.route_message(
        chat_id="chat-123",
        text="Hello, do something",
    )

    assert message_type == "new_task"
    assert task_id is None
    assert extra is None


@pytest.mark.asyncio
async def test_route_cancel_when_task_running():
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register a running task
    await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Running task",
    )

    message_type, task_id, extra = await router.route_message(
        chat_id="chat-456",
        text="/cancel",
    )

    assert message_type == "intervention"
    assert task_id == "task-123"

    # Verify intervention was queued
    task = registry.get_task("task-123")
    intervention = await task.intervention_queue.get()
    assert intervention.action == InterventionAction.CANCEL


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/stop", "cancel", "stop", "取消", "停止"])
async def test_route_cancel_aliases_no_longer_cancel(text: str):
    registry = TaskRegistry()
    router = MessageRouter(registry)

    await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Running task",
    )

    message_type, task_id, extra = await router.route_message(
        chat_id="chat-456",
        text=text,
    )

    assert message_type == "intervention"
    assert task_id == "task-123"
    assert extra is None

    task = registry.get_task("task-123")
    intervention = await task.intervention_queue.get()
    assert intervention.action == InterventionAction.STEER
    assert intervention.message == text


@pytest.mark.asyncio
async def test_route_kill_when_task_running():
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register a running task with asyncio task
    await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Running task",
    )

    async def dummy():
        await asyncio.sleep(10)

    asyncio_task = asyncio.create_task(dummy())
    await registry.set_asyncio_task("task-123", asyncio_task)

    message_type, task_id, extra = await router.route_message(
        chat_id="chat-456",
        text="/kill",
    )

    assert message_type == "intervention"
    assert task_id == "task-123"

    # Wait for cancellation to complete
    try:
        await asyncio.wait_for(asyncio_task, timeout=0.1)
    except asyncio.CancelledError:
        pass

    assert asyncio_task.cancelled()


@pytest.mark.asyncio
async def test_route_steer_for_lite():
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register a running Lite task
    await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Running task",
    )

    message_type, task_id, extra = await router.route_message(
        chat_id="chat-456",
        text="Change to JavaScript",
    )

    assert message_type == "intervention"
    assert task_id == "task-123"

    # Verify steer intervention was queued
    task = registry.get_task("task-123")
    intervention = await task.intervention_queue.get()
    assert intervention.action == InterventionAction.STEER
    assert intervention.message == "Change to JavaScript"


@pytest.mark.asyncio
async def test_route_steer_for_codex_triggers_restart():
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register a running Codex task
    await registry.register_task(
        task_id="task-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="codex",
        description="Running task",
    )

    message_type, task_id, extra = await router.route_message(
        chat_id="chat-456",
        text="Only check README",
    )

    assert message_type == "restart_with_steer"
    assert task_id == "task-123"
    assert extra == "Only check README"

    # Verify cancel intervention was queued
    task = registry.get_task("task-123")
    intervention = await task.intervention_queue.get()
    assert intervention.action == InterventionAction.CANCEL
