from __future__ import annotations

from daimon.agent import AgentManager
from daimon.audio.transcriber import TranscriptionService
from daimon.event_bus import Event
from daimon.events import EXECUTION_REQUESTED
from daimon.execution import ExecutionIntent, ExecutionRequestFactory
from daimon.execution.profiles import (
    INTERACTIVE_MESSAGE_PROFILE,
    QUEUED_TASK_PROFILE,
    TRIGGER_MESSAGE_PROFILE,
)
from daimon.handlers.progress import CodexProgressHandler
from daimon.messaging.messenger import Messenger
from daimon.pipeline.execution import AgentExecutionRunner
from daimon.pipeline.prompt_builder import PromptBuilder
from daimon.storage import Storage
from daimon.verbosity import VerbosityManager


class ExecutionPipeline:
    def __init__(
        self,
        agent: AgentManager,
        storage: Storage,
        prompt_builder: PromptBuilder,
        progress_handler: CodexProgressHandler,
        messenger: Messenger,
        verbosity: VerbosityManager,
        transcriber: TranscriptionService | None = None,
        execution_runner: AgentExecutionRunner | None = None,
        request_factory: ExecutionRequestFactory | None = None,
        task_registry=None,
    ) -> None:
        self._verbosity = verbosity
        self._transcriber = transcriber
        self._request_factory = request_factory or ExecutionRequestFactory(storage)
        self._task_registry = task_registry
        self._runner = execution_runner or AgentExecutionRunner(
            agent,
            storage,
            prompt_builder,
            progress_handler,
            messenger,
        )

    async def handle(self, event: Event) -> None:
        if event.type != EXECUTION_REQUESTED:
            return
        payload = event.payload or {}
        chat_id = payload.get("chat_id")
        text = str(payload.get("text") or "")
        attachments = list(payload.get("attachments") or [])
        if not chat_id or (not text and not attachments):
            return

        source = str(payload.get("source") or "message").strip().lower()
        if self._transcriber and source == "message":
            text, attachments = await self._transcriber.process(text, attachments)
            if not text and not attachments:
                return

        # 检查是否有正在运行的任务，如果有则发送STEER
        if self._task_registry and source == "message":
            task = await self._task_registry.get_task_by_chat(str(chat_id))
            if task and task.status == "running":
                # 发送STEER干预
                from daimon.execution.task_registry import InterventionAction

                await self._task_registry.send_intervention(
                    task.task_id,
                    action=InterventionAction.STEER,
                    message=text,
                )
                # 不创建新任务，直接返回
                return

        await self._verbosity.ensure(str(chat_id))
        reply_to_message_id = payload.get("reply_to_message_id")
        raw_provider = payload.get("requested_provider")
        verbosity_override = payload.get("verbosity_override")
        intent = ExecutionIntent(
            source=source,
            chat_id=str(chat_id),
            text=text,
            attachments=attachments,
            requested_provider=str(raw_provider) if raw_provider is not None else None,
            reply_to_message_id=reply_to_message_id if isinstance(reply_to_message_id, int) else None,
            force_new_session=bool(payload.get("force_new_session")),
            verbosity_override=str(verbosity_override) if verbosity_override else None,
        )
        request = await self._request_factory.build(intent, _resolve_profile(payload))
        request.warm_session = source == "message" and _is_interactive_execution(payload)
        request.runtime_event_payload = payload
        if request.response_session_id is not None:
            payload["session_id"] = request.response_session_id
        if request.response_thread_id:
            payload["thread_id"] = request.response_thread_id
        await self._runner.execute(request)


def _resolve_profile(payload: dict) -> object:
    source = str(payload.get("source") or "message").strip().lower()
    if source == "trigger":
        return TRIGGER_MESSAGE_PROFILE
    if bool(payload.get("force_new_session")):
        return QUEUED_TASK_PROFILE
    execution_mode = str(payload.get("execution_mode") or "interactive").strip().lower()
    if execution_mode == "background":
        return QUEUED_TASK_PROFILE
    return INTERACTIVE_MESSAGE_PROFILE


def _is_interactive_execution(payload: dict) -> bool:
    execution_mode = str(payload.get("execution_mode") or "interactive").strip().lower()
    return execution_mode == "interactive"
