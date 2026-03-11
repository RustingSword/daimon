from __future__ import annotations

from datetime import datetime, timezone

from apscheduler.schedulers import SchedulerNotRunningError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from loguru import logger

from daimon.config import SchedulerJobConfig
from daimon.event_bus import EventBus
from daimon.events import TRIGGER_FIRED


class SchedulerTrigger:
    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        self._scheduler = AsyncIOScheduler(timezone=local_tz)
        self._timezone = local_tz

    async def start(self) -> None:
        self._scheduler.start()
        logger.info("Scheduler started")

    async def stop(self) -> None:
        try:
            self._scheduler.shutdown(wait=False)
        except SchedulerNotRunningError:
            logger.debug("Scheduler stop requested but scheduler was not running")
            return
        logger.info("Scheduler stopped")

    def schedule_jobs(self, jobs: list[SchedulerJobConfig]) -> None:
        for job in jobs:
            if not job.name or not job.cron:
                continue
            try:
                trigger = CronTrigger.from_crontab(job.cron, timezone=self._timezone)
            except Exception:
                logger.exception("Invalid cron expression for job '{}': {}", job.name, job.cron)
                continue
            self._scheduler.add_job(
                self._fire_job,
                trigger=trigger,
                id=f"schedule_{job.name}",
                replace_existing=True,
                kwargs={
                    "name": job.name,
                    "chat_id": job.chat_id,
                    "message": job.message,
                    "verbosity": job.verbosity,
                    "provider": job.provider,
                },
            )
            logger.info("Scheduled job '{}' with cron '{}'", job.name, job.cron)

    async def _fire_job(
        self,
        name: str,
        chat_id: str | None,
        message: str | None,
        verbosity: str | None,
        provider: str | None,
    ) -> None:
        payload = {
            "type": "schedule",
            "name": name,
            "chat_id": chat_id,
            "message": message,
            "verbosity": verbosity,
            "provider": provider,
        }
        await self._event_bus.publish(TRIGGER_FIRED, payload)
