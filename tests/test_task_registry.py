import asyncio
import pytest
from datetime import datetime
from daimon.execution.task_registry import (
    TaskRegistry,
    InterventionAction,
    InterventionResult,
    RunningTask,
)


@pytest.mark.asyncio
async def test_register_and_get_task():
    registry = TaskRegistry()

    task = await registry.register_task(
        task_id="test-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    assert task.task_id == "test-123"
    assert task.chat_id == "chat-456"
    assert task.provider == "lite"
    assert task.status == "running"

    # Get by task_id
    retrieved = await registry.get_task("test-123")
    assert retrieved.task_id == "test-123"

    # Get by chat_id
    retrieved_by_chat = await registry.get_task_by_chat("chat-456")
    assert retrieved_by_chat.task_id == "test-123"


@pytest.mark.asyncio
async def test_unregister_task():
    registry = TaskRegistry()

    await registry.register_task(
        task_id="test-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    await registry.unregister_task("test-123")

    assert await registry.get_task("test-123") is None
    assert await registry.get_task_by_chat("chat-456") is None


@pytest.mark.asyncio
async def test_send_and_receive_intervention():
    registry = TaskRegistry()

    task = await registry.register_task(
        task_id="test-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    # Send intervention
    await registry.send_intervention(
        task_id="test-123",
        action=InterventionAction.STEER,
        message="Change direction",
    )

    # Receive intervention
    intervention = await task.intervention_queue.get()
    assert intervention.action == InterventionAction.STEER
    assert intervention.message == "Change direction"


@pytest.mark.asyncio
async def test_kill_task():
    registry = TaskRegistry()

    task = await registry.register_task(
        task_id="test-123",
        chat_id="chat-456",
        session_id="session-789",
        provider="lite",
        description="Test task",
    )

    # Create a dummy asyncio task
    async def dummy_task():
        await asyncio.sleep(10)

    asyncio_task = asyncio.create_task(dummy_task())
    await registry.set_asyncio_task("test-123", asyncio_task)

    # Kill task
    await registry.kill_task("test-123")

    # Wait for cancellation to complete
    try:
        await asyncio_task
    except asyncio.CancelledError:
        pass

    # Verify task was cancelled
    assert asyncio_task.cancelled()
    assert task.status == "killed"


@pytest.mark.asyncio
async def test_concurrent_access():
    """Test that concurrent operations are safe"""
    registry = TaskRegistry()

    async def register_many(start_id: int):
        tasks = []
        for i in range(10):
            task = await registry.register_task(
                task_id=f"task-{start_id + i}",
                chat_id=f"chat-{start_id + i}",
                session_id=f"session-{start_id + i}",
                provider="lite",
                description=f"Task {start_id + i}",
            )
            tasks.append(task)
        return tasks

    # Run concurrent registrations with different ID ranges
    results = await asyncio.gather(
        register_many(0),
        register_many(10),
    )

    # Verify all tasks registered (should have 20 tasks total)
    assert len(registry._tasks) == 20
