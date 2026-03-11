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
        task = await self.task_registry.get_task_by_chat(chat_id)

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
