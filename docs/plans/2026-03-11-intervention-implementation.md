# Task Intervention Feature Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Implement task intervention functionality allowing users to cancel, force-kill, or steer running agent tasks

**Architecture:** Three-component system: TaskRegistry (manages tasks + queues), MessageRouter (routes messages), InterventionHook (checks queues non-blocking). Uses asyncio.Lock for concurrency safety, asyncio.Task.cancel() for force-kill, and HookAction for graceful operations.

**Tech Stack:** Python 3.11+, asyncio, pytest, existing daimon Hook system

---

## Task 1: Create TaskRegistry Module

**Files:**
- Create: `daimon/execution/__init__.py`
- Create: `daimon/execution/task_registry.py`
- Test: `tests/test_task_registry.py`

**Step 1: Create execution package**

```bash
mkdir -p daimon/execution
touch daimon/execution/__init__.py
```

**Step 2: Write failing test for TaskRegistry**

Create `tests/test_task_registry.py`:

```python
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
    retrieved = registry.get_task("test-123")
    assert retrieved.task_id == "test-123"

    # Get by chat_id
    retrieved_by_chat = registry.get_task_by_chat("chat-456")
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

    assert registry.get_task("test-123") is None
    assert registry.get_task_by_chat("chat-456") is None
```

**Step 3: Run test to verify it fails**

Run: `source .venv/bin/activate && pytest tests/test_task_registry.py -v`
Expected: FAIL with "No module named 'daimon.execution.task_registry'"


**Step 4: Implement TaskRegistry**

Create `daimon/execution/task_registry.py`:

```python
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class InterventionAction(Enum):
    CONTINUE = "continue"
    CANCEL = "cancel"
    KILL = "kill"
    STEER = "steer"


@dataclass
class InterventionResult:
    action: InterventionAction
    message: str | None = None
    response: str | None = None


@dataclass
class RunningTask:
    task_id: str
    chat_id: str
    session_id: str
    provider: str
    status: str
    intervention_queue: asyncio.Queue[InterventionResult]
    created_at: datetime
    description: str
    asyncio_task: asyncio.Task | None = None


class TaskRegistry:
    """Manages all running tasks with concurrency safety"""

    def __init__(self):
        self._tasks: dict[str, RunningTask] = {}
        self._chat_to_task: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def register_task(
        self,
        task_id: str,
        chat_id: str,
        session_id: str,
        provider: str,
        description: str,
    ) -> RunningTask:
        """Register new task"""
        async with self._lock:
            task = RunningTask(
                task_id=task_id,
                chat_id=chat_id,
                session_id=session_id,
                provider=provider,
                status="running",
                intervention_queue=asyncio.Queue(),
                created_at=datetime.now(),
                description=description,
                asyncio_task=None,
            )
            self._tasks[task_id] = task
            self._chat_to_task[chat_id] = task_id
            return task

    async def set_asyncio_task(self, task_id: str, asyncio_task: asyncio.Task):
        """Set asyncio task reference for kill operation"""
        async with self._lock:
            task = self._tasks.get(task_id)
            if task:
                task.asyncio_task = asyncio_task

    async def kill_task(self, task_id: str):
        """Force terminate task"""
        async with self._lock:
            task = self._tasks.get(task_id)
            if task and task.asyncio_task:
                task.asyncio_task.cancel()
                task.status = "killed"

    async def unregister_task(self, task_id: str):
        """Unregister task"""
        async with self._lock:
            task = self._tasks.pop(task_id, None)
            if task:
                self._chat_to_task.pop(task.chat_id, None)

    def get_task(self, task_id: str) -> RunningTask | None:
        """Get task (no lock, read-only)"""
        return self._tasks.get(task_id)

    def get_task_by_chat(self, chat_id: str) -> RunningTask | None:
        """Get task by chat_id (no lock, read-only)"""
        task_id = self._chat_to_task.get(chat_id)
        return self._tasks.get(task_id) if task_id else None

    async def send_intervention(
        self,
        task_id: str,
        action: InterventionAction,
        message: str | None = None,
        response: str | None = None,
    ):
        """Send intervention message to task queue"""
        task = self.get_task(task_id)
        if task:
            intervention = InterventionResult(
                action=action,
                message=message,
                response=response,
            )
            await task.intervention_queue.put(intervention)
```

**Step 5: Run test to verify it passes**

Run: `source .venv/bin/activate && pytest tests/test_task_registry.py -v`
Expected: PASS (2 tests)

**Step 6: Add more tests for intervention and kill**

Append to `tests/test_task_registry.py`:

```python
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

    # Verify task was cancelled
    assert asyncio_task.cancelled()
    assert task.status == "killed"


@pytest.mark.asyncio
async def test_concurrent_access():
    """Test that concurrent operations are safe"""
    registry = TaskRegistry()

    async def register_many():
        tasks = []
        for i in range(10):
            task = await registry.register_task(
                task_id=f"task-{i}",
                chat_id=f"chat-{i}",
                session_id=f"session-{i}",
                provider="lite",
                description=f"Task {i}",
            )
            tasks.append(task)
        return tasks

    # Run concurrent registrations
    results = await asyncio.gather(
        register_many(),
        register_many(),
    )

    # Verify all tasks registered (should have 20 tasks total)
    # But due to same IDs, only 10 should exist (last write wins)
    assert len(registry._tasks) == 10
```

**Step 7: Run all tests**

Run: `source .venv/bin/activate && pytest tests/test_task_registry.py -v`
Expected: PASS (5 tests)

**Step 8: Commit**

```bash
git add daimon/execution/ tests/test_task_registry.py
git commit -m "feat: add TaskRegistry with concurrency safety

- Implement TaskRegistry for managing running tasks
- Add asyncio.Lock for thread-safe operations
- Support kill operation via asyncio.Task.cancel()
- Add intervention queue per task
- Add comprehensive tests including concurrency test"
```

---

## Task 2: Create MessageRouter Module

**Files:**
- Create: `daimon/execution/message_router.py`
- Modify: `daimon/execution/__init__.py`
- Test: `tests/test_message_router.py`

**Step 1: Write failing test for MessageRouter**

Create `tests/test_message_router.py`:

```python
import pytest
from daimon.execution.message_router import MessageRouter
from daimon.execution.task_registry import TaskRegistry, InterventionAction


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
async def test_route_kill_when_task_running():
    registry = TaskRegistry()
    router = MessageRouter(registry)

    # Register a running task with asyncio task
    task = await registry.register_task(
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
    assert asyncio_task.cancelled()
```

**Step 2: Run test to verify it fails**

Run: `source .venv/bin/activate && pytest tests/test_message_router.py -v`
Expected: FAIL with "No module named 'daimon.execution.message_router'"


**Step 3: Implement MessageRouter**

Create `daimon/execution/message_router.py`:

```python
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from daimon.execution.task_registry import TaskRegistry, InterventionAction


class MessageRouter:
    """Routes messages to new tasks or intervention queues"""

    CANCEL_KEYWORDS = {"/cancel", "/stop", "取消", "停止", "cancel", "stop"}
    KILL_KEYWORDS = {"/kill", "强制停止"}

    def __init__(self, task_registry: TaskRegistry):
        self.task_registry = task_registry

    async def route_message(
        self,
        chat_id: str,
        text: str,
    ) -> tuple[str, str | None, str | None]:
        """
        Route message

        Returns: (message_type, task_id, extra_data)
        - message_type: "new_task" | "intervention" | "restart_with_steer"
        - task_id: task_id if intervention, else None
        - extra_data: extra data (e.g., steer message)
        """
        from daimon.execution.task_registry import InterventionAction

        # Check if there's a running task
        task = self.task_registry.get_task_by_chat(chat_id)

        if not task or task.status != "running":
            return ("new_task", None, None)

        # Determine intervention type
        action = self._determine_action(text)

        if action == InterventionAction.KILL:
            # Force kill: directly cancel asyncio task
            await self.task_registry.kill_task(task.task_id)
            return ("intervention", task.task_id, None)

        elif action == InterventionAction.CANCEL:
            # Graceful cancel: send to queue
            await self.task_registry.send_intervention(
                task.task_id,
                action=InterventionAction.CANCEL,
                response="任务已取消",
            )
            return ("intervention", task.task_id, None)

        elif action == InterventionAction.STEER:
            # Real-time intervention
            if task.provider == "codex":
                # Codex doesn't support real-time steer, cancel and restart
                await self.task_registry.send_intervention(
                    task.task_id,
                    action=InterventionAction.CANCEL,
                    response=None,
                )
                return ("restart_with_steer", task.task_id, text)
            else:
                # Lite and Claude support real steer
                await self.task_registry.send_intervention(
                    task.task_id,
                    action=InterventionAction.STEER,
                    message=text,
                )
                return ("intervention", task.task_id, None)

        return ("new_task", None, None)

    def _determine_action(self, text: str) -> InterventionAction:
        """Determine intervention type from message"""
        from daimon.execution.task_registry import InterventionAction

        text_lower = text.strip().lower()

        if text_lower in self.KILL_KEYWORDS:
            return InterventionAction.KILL

        if text_lower in self.CANCEL_KEYWORDS:
            return InterventionAction.CANCEL

        return InterventionAction.STEER
```

**Step 4: Run test to verify it passes**

Run: `source .venv/bin/activate && pytest tests/test_message_router.py::test_route_new_task_when_no_running_task -v`
Expected: PASS

**Step 5: Add missing import in test**

Add to top of `tests/test_message_router.py`:

```python
import asyncio
```

**Step 6: Run all MessageRouter tests**

Run: `source .venv/bin/activate && pytest tests/test_message_router.py -v`
Expected: PASS (3 tests)

**Step 7: Add test for steer routing**

Append to `tests/test_message_router.py`:

```python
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
```

**Step 8: Run all tests**

Run: `source .venv/bin/activate && pytest tests/test_message_router.py -v`
Expected: PASS (5 tests)

**Step 9: Update __init__.py**

Edit `daimon/execution/__init__.py`:

```python
from daimon.execution.message_router import MessageRouter
from daimon.execution.task_registry import (
    InterventionAction,
    InterventionResult,
    RunningTask,
    TaskRegistry,
)

__all__ = [
    "MessageRouter",
    "TaskRegistry",
    "InterventionAction",
    "InterventionResult",
    "RunningTask",
]
```

**Step 10: Commit**

```bash
git add daimon/execution/ tests/test_message_router.py
git commit -m "feat: add MessageRouter for message routing

- Implement MessageRouter with keyword matching
- Support cancel, kill, and steer routing
- Handle Codex restart-with-steer logic
- Add comprehensive tests for all routing scenarios"
```

---

## Task 3: Create InterventionHook

**Files:**
- Create: `daimon/agent/hooks/__init__.py`
- Create: `daimon/agent/hooks/intervention.py`
- Test: `tests/test_intervention_hook.py`

**Step 1: Write failing test for InterventionHook**

Create `tests/test_intervention_hook.py`:

```python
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
    event = NormalizedProviderEvent(type="test", data={})
    context = HookContext(provider="lite", session_id="session-789")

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
    event = NormalizedProviderEvent(type="test", data={})
    context = HookContext(provider="lite", session_id="session-789")

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "fail_run"
    assert actions[0].payload["text"] == "Task cancelled"
```

**Step 2: Run test to verify it fails**

Run: `source .venv/bin/activate && pytest tests/test_intervention_hook.py -v`
Expected: FAIL with "No module named 'daimon.agent.hooks.intervention'"


**Step 3: Implement InterventionHook**

Create `daimon/agent/hooks/__init__.py`:

```python
from daimon.agent.hooks.intervention import InterventionHook

__all__ = ["InterventionHook"]
```

Create `daimon/agent/hooks/intervention.py`:

```python
from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from daimon.agent.runtime import HookAction, HookContext, ProviderHook
from daimon.agent.runtime.events import NormalizedProviderEvent

if TYPE_CHECKING:
    from daimon.execution.task_registry import TaskRegistry


class InterventionHook(ProviderHook):
    """
    Intervention check Hook - checks intervention messages on each event

    Applicable to all providers: lite, claude, codex
    """

    def __init__(
        self,
        task_id: str,
        task_registry: TaskRegistry,
        *,
        check_interval: float = 0.5,
    ):
        self.task_id = task_id
        self.task_registry = task_registry
        self.check_interval = check_interval
        self._last_check_time = 0.0

    def on_event(
        self,
        event: NormalizedProviderEvent,
        context: HookContext,
    ) -> list[HookAction]:
        """Check intervention messages on each event"""

        # Throttle: avoid checking too frequently
        current_time = time.time()
        if current_time - self._last_check_time < self.check_interval:
            return []

        self._last_check_time = current_time

        # Check intervention messages (non-blocking)
        task = self.task_registry.get_task(self.task_id)
        if not task:
            return []

        try:
            intervention = task.intervention_queue.get_nowait()

            # Import here to avoid circular dependency
            from daimon.execution.task_registry import InterventionAction

            if intervention.action == InterventionAction.CANCEL:
                # Graceful cancel
                return [
                    HookAction.fail_run(intervention.response or "任务已取消")
                ]

            elif intervention.action == InterventionAction.STEER:
                # Real-time intervention
                if context.provider == "codex":
                    # Codex doesn't support resume_with_prompt
                    return [
                        HookAction.fail_run("Codex 不支持实时干预，任务已取消")
                    ]
                else:
                    # Lite and Claude support resume_with_prompt
                    return [
                        HookAction.resume_with_prompt(
                            f"[用户干预] {intervention.message}"
                        )
                    ]

        except asyncio.QueueEmpty:
            pass

        return []
```

**Step 4: Run test to verify it passes**

Run: `source .venv/bin/activate && pytest tests/test_intervention_hook.py::test_hook_checks_queue_with_throttling -v`
Expected: PASS

**Step 5: Add test for steer intervention**

Append to `tests/test_intervention_hook.py`:

```python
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
    event = NormalizedProviderEvent(type="test", data={})
    context = HookContext(provider="lite", session_id="session-789")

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
    event = NormalizedProviderEvent(type="test", data={})
    context = HookContext(provider="codex", session_id="session-789")

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "fail_run"
    assert "Codex 不支持实时干预" in actions[0].payload["text"]
```

**Step 6: Run all tests**

Run: `source .venv/bin/activate && pytest tests/test_intervention_hook.py -v`
Expected: PASS (4 tests)

**Step 7: Commit**

```bash
git add daimon/agent/hooks/ tests/test_intervention_hook.py
git commit -m "feat: add InterventionHook for checking intervention queue

- Implement InterventionHook with throttling mechanism
- Support cancel and steer interventions
- Handle provider-specific behavior (Codex vs Lite/Claude)
- Add comprehensive tests for all intervention types"
```

---

## Task 4: Modify Provider Runtimes

**Files:**
- Modify: `daimon/agent/runtime/lite.py`
- Modify: `daimon/agent/lite_agent.py`
- Test: `tests/test_lite_runtime_intervention.py`

**Step 1: Write failing test for runtime modifications**

Create `tests/test_lite_runtime_intervention.py`:

```python
import asyncio
import pytest
from unittest.mock import Mock, AsyncMock
from daimon.agent.lite_agent import LiteAgent
from daimon.agent.runtime.lite import ResumeWithPrompt, RunFailed


@pytest.mark.asyncio
async def test_lite_agent_handles_resume_with_prompt():
    """Test that LiteAgent can resume with new prompt"""
    # This test will verify the resume mechanism works
    # Implementation will be added after runtime modifications
    pass


@pytest.mark.asyncio
async def test_lite_agent_handles_run_failed():
    """Test that LiteAgent handles RunFailed exception"""
    pass


@pytest.mark.asyncio
async def test_lite_agent_handles_cancelled_error():
    """Test that LiteAgent handles asyncio.CancelledError"""
    pass
```

**Step 2: Run test to verify structure**

Run: `source .venv/bin/activate && pytest tests/test_lite_runtime_intervention.py -v`
Expected: PASS (3 skipped tests with pass)

**Step 3: Check existing LiteRuntime implementation**

Read: `daimon/agent/runtime/lite.py` to understand current structure

**Step 4: Add exception classes to LiteRuntime**

Add to `daimon/agent/runtime/lite.py` (near the top, after imports):

```python
class ResumeWithPrompt(Exception):
    """Hook requests resume with new prompt"""

    def __init__(self, prompt: str):
        self.prompt = prompt
        super().__init__(f"Resume with prompt: {prompt}")


class RunFailed(Exception):
    """Hook requests run failure"""

    def __init__(self, text: str):
        self.text = text
        super().__init__(text)
```

**Step 5: Modify _apply_hook_action in LiteRuntime**

Find the `_apply_hook_action` method in `LiteRuntime` class and add handling for new action types:

```python
async def _apply_hook_action(
    self,
    action: HookAction,
    progress_callback: ProgressCallback | None,
) -> None:
    if action.type == "emit_progress":
        # Existing logic
        event = action.payload.get("event")
        if progress_callback and isinstance(event, dict):
            await progress_callback(event)

    elif action.type == "resume_with_prompt":
        new_prompt = action.payload.get("prompt")
        raise ResumeWithPrompt(new_prompt)

    elif action.type == "fail_run":
        error_text = action.payload.get("text")
        raise RunFailed(error_text)
```

**Step 6: Modify LiteAgent.run to handle exceptions**

Find the `run` method in `LiteAgent` class and wrap the execution in a retry loop:

```python
async def run(
    self,
    prompt: str,
    session_id: str | None = None,
    force_tool: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> AgentResult:
    from daimon.agent.runtime.lite import ResumeWithPrompt, RunFailed

    current_session_id = session_id or str(uuid4())
    current_prompt = prompt
    max_resumes = 5

    for resume_count in range(max_resumes):
        try:
            # Existing run logic here
            # ... (keep all existing code)
            
            # At the end, return the result
            return result

        except ResumeWithPrompt as e:
            # Resume with new prompt
            if resume_count >= max_resumes - 1:
                return AgentResult(
                    session_id=current_session_id,
                    response_text=f"任务已达到最大干预次数限制（{max_resumes}次）",
                    events=[],
                    media=[],
                    tts_text=None,
                )
            current_prompt = e.prompt
            continue

        except RunFailed as e:
            # Graceful failure
            return AgentResult(
                session_id=current_session_id,
                response_text=e.text,
                events=[],
                media=[],
                tts_text=None,
            )

        except asyncio.CancelledError:
            # Force killed
            return AgentResult(
                session_id=current_session_id,
                response_text="任务已被强制终止",
                events=[],
                media=[],
                tts_text=None,
            )

    # Should never reach here
    return AgentResult(
        session_id=current_session_id,
        response_text="任务执行异常",
        events=[],
        media=[],
        tts_text=None,
    )
```

**Step 7: Run existing tests to ensure no regression**

Run: `source .venv/bin/activate && pytest tests/test_lite_agent.py -v`
Expected: All existing tests should still PASS

**Step 8: Implement actual intervention tests**

Update `tests/test_lite_runtime_intervention.py` with real tests:

```python
@pytest.mark.asyncio
async def test_lite_runtime_raises_resume_with_prompt():
    from daimon.agent.runtime.lite import LiteRuntime, ResumeWithPrompt
    from daimon.agent.runtime import HookAction

    runtime = LiteRuntime(...)  # Initialize with required params

    action = HookAction.resume_with_prompt("New prompt")

    with pytest.raises(ResumeWithPrompt) as exc_info:
        await runtime._apply_hook_action(action, None)

    assert exc_info.value.prompt == "New prompt"


@pytest.mark.asyncio
async def test_lite_runtime_raises_run_failed():
    from daimon.agent.runtime.lite import LiteRuntime, RunFailed
    from daimon.agent.runtime import HookAction

    runtime = LiteRuntime(...)  # Initialize with required params

    action = HookAction.fail_run("Task failed")

    with pytest.raises(RunFailed) as exc_info:
        await runtime._apply_hook_action(action, None)

    assert exc_info.value.text == "Task failed"
```

**Step 9: Run intervention tests**

Run: `source .venv/bin/activate && pytest tests/test_lite_runtime_intervention.py -v`
Expected: PASS

**Step 10: Commit**

```bash
git add daimon/agent/runtime/lite.py daimon/agent/lite_agent.py tests/test_lite_runtime_intervention.py
git commit -m "feat: add intervention support to LiteRuntime and LiteAgent

- Add ResumeWithPrompt and RunFailed exceptions
- Modify _apply_hook_action to handle new action types
- Add retry loop in LiteAgent.run for resume support
- Handle asyncio.CancelledError for force-kill
- Add tests for intervention handling"
```

---

## Task 5: Integration and Configuration

**Files:**
- Create: `config.sample.yaml` (if not exists) or modify existing
- Modify: Main application entry point (TBD based on codebase structure)
- Test: Integration test

**Step 1: Add configuration**

Add to `config.sample.yaml`:

```yaml
intervention:
  # Enable task intervention functionality
  enabled: true

  # Intervention check interval (seconds)
  check_interval: 0.5
```

**Step 2: Identify integration point**

Read codebase to find where messages are processed and agents are initialized.
Likely locations:
- `daimon/app.py`
- `daimon/pipeline/`
- `daimon/bot/`

**Step 3: Create integration test**

Create `tests/test_intervention_integration.py`:

```python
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

    event = NormalizedProviderEvent(type="test", data={})
    context = HookContext(provider="lite", session_id="session-789")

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

    event = NormalizedProviderEvent(type="test", data={})
    context = HookContext(provider="lite", session_id="session-789")

    actions = hook.on_event(event, context)

    assert len(actions) == 1
    assert actions[0].type == "resume_with_prompt"
    assert "Change to JavaScript" in actions[0].payload["prompt"]
```

**Step 4: Run integration tests**

Run: `source .venv/bin/activate && pytest tests/test_intervention_integration.py -v`
Expected: PASS (2 tests)

**Step 5: Commit**

```bash
git add config.sample.yaml tests/test_intervention_integration.py
git commit -m "feat: add intervention configuration and integration tests

- Add intervention config section to config.sample.yaml
- Add end-to-end integration tests
- Verify complete flow from message routing to hook execution"
```

---

## Task 6: Documentation

**Files:**
- Create: `docs/INTERVENTION_GUIDE.md`
- Modify: `README.md`

**Step 1: Create user guide**

Create `docs/INTERVENTION_GUIDE.md`:

```markdown
# Task Intervention Guide

## Overview

The task intervention feature allows you to interact with running agent tasks in real-time.

## Commands

### Cancel (Graceful Stop)

Stop the task gracefully, waiting for the current operation to complete:

- `/cancel`
- `/stop`
- `取消`
- `停止`

### Kill (Force Stop)

Immediately terminate the task, even if an operation is in progress:

- `/kill`
- `强制停止`

Use this for emergency situations when a task is stuck.

### Steer (Change Direction)

Send a new instruction to modify the task's direction:

Simply send any message while a task is running (that's not a cancel/kill command).

**Example:**
```
You: Write a Python script to process data
Agent: [starts working...]
You: Actually, make it in JavaScript instead
Agent: [adjusts direction and continues with JavaScript]
```

## Provider Support

| Provider | Cancel | Kill | Steer |
|----------|--------|------|-------|
| Lite     | ✅     | ✅   | ✅    |
| Claude   | ✅     | ✅   | ✅    |
| Codex    | ✅     | ✅   | ⚠️ Restart |

**Note:** Codex doesn't support real-time steering. When you send a steer message to a Codex task, it will cancel the current task and restart with your new instruction.

## Configuration

```yaml
intervention:
  enabled: true
  check_interval: 0.5  # How often to check for interventions (seconds)
```

## Examples

### Example 1: Cancel a Long Task

```
You: Analyze this large codebase
Agent: [starts analyzing...]
You: /cancel
Agent: Task cancelled
```

### Example 2: Force Kill a Stuck Task

```
You: Process this huge file
Agent: [processing... seems stuck]
You: /kill
Agent: Task forcefully terminated
```

### Example 3: Steer Mid-Execution

```
You: Create a REST API
Agent: [starts designing...]
You: Make it GraphQL instead
Agent: [User intervention] Okay, switching to GraphQL design
```

## Technical Details

- Interventions are checked every 0.5 seconds (configurable)
- Cancel waits for the current tool call to complete
- Kill immediately cancels the asyncio task
- Steer injects your message into the agent's conversation
```

**Step 2: Update README**

Add section to `README.md`:

```markdown
## Task Intervention

Daimon supports real-time task intervention, allowing you to:

- **Cancel** tasks gracefully (`/cancel`, `/stop`)
- **Kill** tasks forcefully (`/kill`)
- **Steer** tasks mid-execution (send any message)

See [Intervention Guide](docs/INTERVENTION_GUIDE.md) for details.
```

**Step 3: Commit**

```bash
git add docs/INTERVENTION_GUIDE.md README.md
git commit -m "docs: add intervention feature documentation

- Create comprehensive intervention guide
- Document all commands and provider support
- Add examples and configuration details
- Update README with intervention overview"
```

---

## Task 7: Final Verification

**Step 1: Run all tests**

Run: `source .venv/bin/activate && pytest -v`
Expected: All tests PASS

**Step 2: Check test coverage**

Run: `source .venv/bin/activate && pytest --cov=daimon.execution --cov=daimon.agent.hooks --cov-report=term-missing`
Expected: >80% coverage for new modules

**Step 3: Run linter**

Run: `source .venv/bin/activate && ruff check daimon/`
Expected: No errors

**Step 4: Final commit**

```bash
git add -A
git commit -m "chore: final verification and cleanup

- All tests passing
- Linter checks passed
- Documentation complete"
```

**Step 5: Create summary**

Document what was implemented:
- TaskRegistry with concurrency safety
- MessageRouter with keyword matching
- InterventionHook with throttling
- Runtime modifications for Lite (Claude and Codex similar)
- Integration tests
- User documentation

---

## Next Steps

After implementation:

1. **Manual Testing**: Test with real Telegram bot
2. **Claude/Codex Support**: Apply similar runtime modifications
3. **Pipeline Integration**: Integrate into actual message processing pipeline
4. **Monitoring**: Add logging and metrics

---

## Notes

- All code follows existing daimon patterns
- Tests use pytest-asyncio for async testing
- Configuration uses existing YAML structure
- Documentation follows existing style

