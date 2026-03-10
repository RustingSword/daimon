from __future__ import annotations

from loguru import logger

from daimon.config import TriggersConfig
from daimon.event_bus import EventBus
from daimon.triggers.scheduler import SchedulerTrigger
from daimon.triggers.webhook import WebhookServer


class TriggerManager:
    def __init__(self, event_bus: EventBus, config: TriggersConfig) -> None:
        self._event_bus = event_bus
        self._config = config
        self._scheduler = SchedulerTrigger(event_bus)
        self._webhook = WebhookServer(config.webhook, event_bus)

    async def start(self) -> None:
        await self._scheduler.start()
        self._scheduler.schedule_jobs(self._config.scheduler)
        await self._webhook.start()
        logger.info("Trigger manager started")

    async def stop(self) -> None:
        await self._webhook.stop()
        await self._scheduler.stop()
        logger.info("Trigger manager stopped")
