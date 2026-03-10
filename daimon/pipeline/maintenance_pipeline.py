from __future__ import annotations

from daimon.agent import AgentManager
from daimon.event_bus import Event
from daimon.events import MAINTENANCE_REQUESTED
from daimon.memory import MemoryManager
from daimon.messaging.messenger import Messenger
from daimon.pipeline.compact import execute_compact
from daimon.storage import Storage


class MaintenancePipeline:
    def __init__(
        self,
        agent: AgentManager,
        storage: Storage,
        memory: MemoryManager,
        messenger: Messenger,
    ) -> None:
        self._agent = agent
        self._storage = storage
        self._memory = memory
        self._messenger = messenger

    async def handle(self, event: Event) -> None:
        if event.type != MAINTENANCE_REQUESTED:
            return
        payload = event.payload or {}
        action = str(payload.get("action") or "").strip().lower()
        if action != "compact":
            return
        await self._handle_compact(payload)

    async def _handle_compact(self, payload: dict) -> None:
        chat_id = payload.get("chat_id")
        thread_id = payload.get("thread_id")
        session_id = payload.get("session_id")
        requested_provider = payload.get("provider")
        if not chat_id or not thread_id:
            return
        provider = self._agent.resolve_with_fallback(
            str(requested_provider) if requested_provider is not None else None
        )
        await execute_compact(
            agent=self._agent,
            storage=self._storage,
            memory=self._memory,
            messenger=self._messenger,
            chat_id=str(chat_id),
            thread_id=str(thread_id),
            session_id=session_id,
            provider=provider,
            restore_on_failure=True,
        )
