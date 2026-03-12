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

    async def kill_task(self, task_id: str) -> bool:
        """Force terminate task

        Returns:
            bool: True if task was killed, False if task not found
        """
        async with self._lock:
            task = self._tasks.get(task_id)
            if task and task.asyncio_task:
                task.asyncio_task.cancel()
                task.status = "killed"
                return True
            return False

    async def unregister_task(self, task_id: str):
        """Unregister task"""
        async with self._lock:
            task = self._tasks.pop(task_id, None)
            if task:
                self._chat_to_task.pop(task.chat_id, None)

    def get_task(self, task_id: str) -> RunningTask | None:
        """Get task by ID (lock-free read, dict access is atomic in Python)"""
        return self._tasks.get(task_id)

    async def get_task_by_chat(self, chat_id: str) -> RunningTask | None:
        """Get task by chat_id with lock protection"""
        async with self._lock:
            task_id = self._chat_to_task.get(chat_id)
            return self._tasks.get(task_id) if task_id else None

    async def send_intervention(
        self,
        task_id: str,
        action: InterventionAction,
        message: str | None = None,
        response: str | None = None,
    ) -> bool:
        """Send intervention message to task queue

        Returns:
            bool: True if intervention was sent, False if task not found
        """
        from loguru import logger

        task = self.get_task(task_id)
        if task:
            intervention = InterventionResult(
                action=action,
                message=message,
                response=response,
            )
            await task.intervention_queue.put(intervention)
            logger.info(
                "Intervention sent: task_id={} action={} queue_size={}",
                task_id,
                action.value,
                task.intervention_queue.qsize(),
            )
            return True
        logger.warning("Intervention failed: task_id={} not found", task_id)
        return False
