from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from daimon.agent.provider import RuntimeStatusSnapshot
from daimon.workers import ActiveTaskSnapshot, QueueWorker


@dataclass(slots=True)
class WorkerSnapshot:
    name: str
    pending: int
    active: list[ActiveTaskSnapshot]


RuntimeSnapshotGetter = Callable[[], Awaitable[list[RuntimeStatusSnapshot]]]


@dataclass(slots=True)
class TaskStatusSnapshot:
    workers: list[WorkerSnapshot]
    runtimes: list[RuntimeStatusSnapshot]


class TaskStatusProvider:
    def __init__(
        self,
        workers: list[QueueWorker],
        runtime_snapshot_getter: RuntimeSnapshotGetter | None = None,
    ) -> None:
        self._workers = workers
        self._runtime_snapshot_getter = runtime_snapshot_getter

    async def snapshot(self) -> TaskStatusSnapshot:
        worker_snapshots: list[WorkerSnapshot] = []
        for worker in self._workers:
            active = await worker.snapshot()
            worker_snapshots.append(
                WorkerSnapshot(
                    name=worker.name,
                    pending=worker.pending_count(),
                    active=active,
                )
            )
        runtime_snapshots = await self._runtime_snapshot_getter() if self._runtime_snapshot_getter else []
        return TaskStatusSnapshot(
            workers=worker_snapshots,
            runtimes=runtime_snapshots,
        )
