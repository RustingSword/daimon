from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv
from loguru import logger

from daimon.agent import AgentManager
from daimon.audio.transcriber import TranscriptionService
from daimon.audio.tts import TTSService
from daimon.config import AppConfig
from daimon.event_bus import Event, EventBus
from daimon.events import (
    TELEGRAM_COMMAND,
    TELEGRAM_MESSAGE_RECEIVED,
    TELEGRAM_MESSAGE_SENT,
    TRIGGER_FIRED,
)
from daimon.execution import ExecutionRequestFactory, TaskRegistry
from daimon.execution.ingress import ExecutionIngress
from daimon.handlers.command_router import CommandRouter
from daimon.handlers.message_sent import MessageSentHandler
from daimon.handlers.progress import CodexProgressHandler
from daimon.handlers.trigger_dispatcher import TriggerDispatcher
from daimon.health_server import HealthServer
from daimon.memory import MemoryManager
from daimon.messaging.bundler import MessageBundler
from daimon.messaging.messenger import Messenger
from daimon.pipeline.execution import AgentExecutionRunner
from daimon.pipeline.execution_pipeline import ExecutionPipeline
from daimon.pipeline.maintenance_pipeline import MaintenancePipeline
from daimon.pipeline.prompt_builder import PromptBuilder
from daimon.storage import Storage
from daimon.summarizer import SessionSummarizer
from daimon.tasks import TaskStatusProvider
from daimon.telegram import TelegramBot
from daimon.triggers import TriggerManager
from daimon.verbosity import VerbosityManager
from daimon.workers import QueueWorker

load_dotenv()


class DaimonApp:
    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._event_bus = EventBus()
        self._storage = Storage(config.storage, default_provider=config.agent.provider)
        self._memory = MemoryManager(config.memory)
        self._agent = AgentManager(config.agent, memory=self._memory)
        self._health_server = HealthServer()
        self._transcriber = TranscriptionService(
            config.openai.audio,
            os.getenv("OPENAI_API_KEY"),
            config.openai.base_url,
        )
        self._tts = TTSService(config.tts, config.telegram.media_dir)
        self._telegram = TelegramBot(config.telegram, self._event_bus)
        self._triggers = TriggerManager(self._event_bus, config.triggers)
        self._summarizer = SessionSummarizer(
            model=config.agent.lite.model,
            api_key=os.getenv("LITE_AGENT_API_KEY"),
            base_url=os.getenv("LITE_AGENT_BASE_URL"),
        )

        self._messenger = Messenger(self._event_bus, self._storage, tts=self._tts)
        self._verbosity = VerbosityManager(self._storage, config.output.verbosity)
        self._progress = CodexProgressHandler(self._messenger, self._storage, self._verbosity)
        self._message_sent_handler = MessageSentHandler(self._storage)
        self._prompt_builder = PromptBuilder(
            self._memory,
            workspace_dir=config.agent.workspace_dir,
        )
        self._task_registry = TaskRegistry()
        self._request_factory = ExecutionRequestFactory(self._storage)
        self._execution_runner = AgentExecutionRunner(
            self._agent,
            self._storage,
            self._prompt_builder,
            self._progress,
            self._messenger,
            task_registry=self._task_registry,
            summarizer=self._summarizer,
        )
        self._execution_ingress = ExecutionIngress()
        self._execution_pipeline = ExecutionPipeline(
            self._agent,
            self._storage,
            self._prompt_builder,
            self._progress,
            self._messenger,
            self._verbosity,
            self._transcriber,
            self._execution_runner,
            self._request_factory,
            task_registry=self._task_registry,
        )
        self._message_worker = QueueWorker(
            self._execution_pipeline.handle,
            name="interactive-worker",
            concurrency=config.workers.message_concurrency,
        )
        self._task_worker = QueueWorker(
            self._execution_pipeline.handle,
            name="background-worker",
            concurrency=config.workers.task_concurrency,
        )
        self._maintenance_pipeline = MaintenancePipeline(
            self._agent,
            self._storage,
            self._memory,
            self._messenger,
        )
        self._maintenance_worker = QueueWorker(
            self._maintenance_pipeline.handle,
            name="maintenance-worker",
            concurrency=1,
        )
        self._command_worker = QueueWorker(
            self._handle_command,
            name="command-worker",
            concurrency=config.workers.command_concurrency,
        )
        self._command_router = CommandRouter(
            self._messenger,
            self._storage,
            self._agent,
            self._memory,
            config.agent.workspace_dir,
            config.config_path,
            self._verbosity,
            self._task_worker.enqueue,
            TaskStatusProvider(
                [
                    self._message_worker,
                    self._command_worker,
                    self._task_worker,
                    self._maintenance_worker,
                ],
                self._agent.runtime_snapshots,
            ),
            self._execution_runner,
            self._request_factory,
            enqueue_maintenance=self._maintenance_worker.enqueue,
            task_registry=self._task_registry,
        )
        self._trigger_dispatcher = TriggerDispatcher(self._task_worker.enqueue)
        self._bundler = MessageBundler(
            config.telegram.bundle_wait_seconds,
            self._message_worker.enqueue,
            self._execution_ingress.from_telegram_payload,
        )

        self._event_bus.subscribe(TELEGRAM_MESSAGE_RECEIVED, self._bundler.handle_event)
        self._event_bus.subscribe(TELEGRAM_COMMAND, self._command_worker.enqueue)
        self._event_bus.subscribe(TELEGRAM_MESSAGE_SENT, self._message_sent_handler.handle)
        self._event_bus.subscribe(TRIGGER_FIRED, self._trigger_dispatcher.handle)

    async def _handle_command(self, event: Event) -> None:
        await self._command_router.handle(event)

    async def start(self) -> None:
        self._health_server.start()
        await self._storage.connect()
        await self._memory.connect()
        await self._triggers.start()
        await self._telegram.start()
        await self._send_startup_message()
        await self._message_worker.start()
        await self._task_worker.start()
        await self._maintenance_worker.start()
        await self._command_worker.start()
        await self._idle()

    async def stop(self) -> None:
        self._health_server.stop()
        await self._telegram.stop()
        await self._triggers.stop()
        await self._bundler.flush_all()
        await self._message_worker.stop()
        await self._task_worker.stop()
        await self._maintenance_worker.stop()
        await self._command_worker.stop()
        await self._agent.close()
        await self._memory.close()
        await self._storage.close()

    async def _idle(self) -> None:
        logger.info("Daimon app running")
        stop_event = asyncio.Event()
        await stop_event.wait()

    async def _send_startup_message(self) -> None:
        cfg = self._config.telegram
        if not cfg.startup_notify:
            return
        if not cfg.startup_chat_id:
            logger.warning("Startup notify enabled but startup_chat_id not set")
            return
        message = cfg.startup_message or "Daimon 已就绪 ✅"
        await self._messenger.send_message(
            str(cfg.startup_chat_id),
            message,
            with_session_prefix=False,
        )
