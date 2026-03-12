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
        from loguru import logger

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

            logger.info(
                "Intervention detected: task_id={} action={} event_type={}",
                self.task_id,
                intervention.action.value,
                event.type,
            )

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
