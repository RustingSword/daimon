from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from loguru import logger

from daimon.agent import AgentManager
from daimon.agent.codex_provider import CodexProcessError, CodexTimeoutError
from daimon.agent.copilot_provider import CopilotProcessError, CopilotTimeoutError
from daimon.agent.session import SessionCorruptedError
from daimon.handlers.progress import CodexProgressHandler
from daimon.messaging.messenger import Messenger
from daimon.pipeline.prompt_builder import PromptBuilder
from daimon.storage import Storage

StartMessageFactory = Callable[[Any, str, str], str | None]
CompletionMessageFactory = Callable[[Any, str], str | None]


@dataclass(slots=True)
class ExecutionRequest:
    chat_id: str
    text: str
    attachments: list[dict[str, Any]] = field(default_factory=list)
    runtime_event_payload: dict[str, Any] | None = None
    provider_candidates: tuple[str | None, ...] = ()
    requested_provider: str | None = None
    reject_invalid_provider: bool = False
    invalid_provider_message: str | None = None
    session_thread_id: str | None = None
    response_session_id: int | None = None
    response_thread_id: str | None = None
    activate_on_start: bool = False
    activate_on_complete: bool = True
    with_session_prefix: bool = True
    verbosity_override: str | None = None
    include_agents_instructions: bool | None = None
    warm_session: bool = False
    timeout_message: str = "任务执行超时，请稍后再试。"
    failure_message_prefix: str = "任务执行失败: "
    corrupted_session_message: str = "当前会话历史已损坏，请使用 `/new` 创建新会话。"
    start_message_factory: StartMessageFactory | None = None
    completion_message_factory: CompletionMessageFactory | None = None


class SessionProgressBridge:
    def __init__(
        self,
        *,
        storage: Storage,
        progress_handler: CodexProgressHandler,
        messenger: Messenger,
        chat_id: str,
        run_provider: str,
        request: ExecutionRequest,
        summarizer=None,
    ) -> None:
        self._storage = storage
        self._progress = progress_handler
        self._messenger = messenger
        self._chat_id = chat_id
        self._run_provider = run_provider
        self._request = request
        self._session_record = None
        self._response_session_id = request.response_session_id
        self._response_thread_id = request.response_thread_id
        self._start_notified = False
        self._summarizer = summarizer
        self._should_generate_summary = request.session_thread_id is None and request.response_session_id is None
        self._summary_requested = False

    @property
    def session_record(self):
        return self._session_record

    async def handle(self, codex_event: dict[str, Any]) -> None:
        event_type = codex_event.get("type")
        if event_type == "thread.started":
            await self._handle_thread_started(codex_event.get("thread_id"))
        elif event_type == "thread.updated":
            await self._handle_thread_updated(
                codex_event.get("old_thread_id"),
                codex_event.get("new_thread_id"),
            )

        await self._progress.handle(
            self._chat_id,
            codex_event,
            session_id=self._response_session_id,
            verbosity_override=self._request.verbosity_override,
        )

    async def finalize(self, thread_id: str | None) -> None:
        if not thread_id:
            return
        self._session_record = await self._storage.upsert_session(
            self._chat_id,
            thread_id,
            self._run_provider,
            set_active=self._request.activate_on_complete,
        )
        self._response_session_id = self._session_record.session_id
        self._response_thread_id = self._session_record.thread_id
        self._sync_runtime_payload()
        if self._request.completion_message_factory and not self._start_notified:
            text = self._request.completion_message_factory(self._session_record, self._run_provider)
            if text:
                await self._messenger.send_markdown(
                    self._chat_id,
                    text,
                    with_session_prefix=False,
                    session_id=self._session_record.session_id,
                    thread_id=self._session_record.thread_id,
                )

    def response_context(self) -> tuple[int | None, str | None]:
        return self._response_session_id, self._response_thread_id

    async def _handle_thread_started(self, thread_id: str | None) -> None:
        if not thread_id:
            return
        if self._session_record and getattr(self._session_record, "thread_id", None) == thread_id:
            return
        self._session_record = await self._storage.upsert_session(
            self._chat_id,
            str(thread_id),
            self._run_provider,
            set_active=self._request.activate_on_start,
        )
        self._response_session_id = self._session_record.session_id
        self._response_thread_id = self._session_record.thread_id
        self._sync_runtime_payload()

        # 只在新会话的首条消息上生成一次摘要，避免续聊时重复覆盖。
        if self._summarizer and self._request.text and self._should_generate_summary and not self._summary_requested:
            import asyncio

            self._summary_requested = True
            asyncio.create_task(self._generate_and_save_summary())

        if self._request.start_message_factory and not self._start_notified:
            self._start_notified = True
            text = self._request.start_message_factory(self._session_record, self._request.text, self._run_provider)
            if text:
                await self._messenger.send_markdown(
                    self._chat_id,
                    text,
                    with_session_prefix=False,
                    session_id=self._session_record.session_id,
                    thread_id=self._session_record.thread_id,
                )

    async def _generate_and_save_summary(self) -> None:
        """异步生成并保存 session 摘要"""
        try:
            if not self._session_record or not self._summarizer:
                return
            summary = await self._summarizer.generate_summary(self._request.text)
            if summary:
                await self._storage.update_session_summary(
                    self._session_record.session_id,
                    summary,
                )
                logger.debug(
                    "Session {} summary generated: {}",
                    self._session_record.session_id,
                    summary,
                )
        except Exception as exc:
            logger.warning("Failed to generate session summary: {}", exc)

    async def _handle_thread_updated(self, old_thread_id: str | None, new_thread_id: str | None) -> None:
        if not old_thread_id or not new_thread_id:
            return
        updated_record = await self._storage.update_session_thread_id(self._chat_id, old_thread_id, new_thread_id)
        if not updated_record:
            return
        self._session_record = updated_record
        self._response_session_id = updated_record.session_id
        self._response_thread_id = updated_record.thread_id
        self._sync_runtime_payload()
        logger.info(
            "Session {} thread_id updated: {} -> {}",
            updated_record.session_id,
            old_thread_id,
            new_thread_id,
        )

    def _sync_runtime_payload(self) -> None:
        payload = self._request.runtime_event_payload
        if payload is None:
            return
        if self._response_session_id is not None:
            payload["session_id"] = self._response_session_id
        if self._response_thread_id:
            payload["thread_id"] = self._response_thread_id


class AgentExecutionRunner:
    def __init__(
        self,
        agent: AgentManager,
        storage: Storage,
        prompt_builder: PromptBuilder,
        progress_handler: CodexProgressHandler,
        messenger: Messenger,
        task_registry=None,
        summarizer=None,
    ) -> None:
        self._agent = agent
        self._storage = storage
        self._prompt_builder = prompt_builder
        self._progress = progress_handler
        self._messenger = messenger
        self._task_registry = task_registry
        self._summarizer = summarizer

    async def execute(self, request: ExecutionRequest) -> bool:
        run_provider = await self._resolve_provider(request)
        if not run_provider:
            return False

        # 生成task_id并注册任务
        import uuid

        task_id = str(uuid.uuid4())
        task = None
        if self._task_registry:
            session_id = str(request.response_session_id or "unknown")
            task = await self._task_registry.register_task(
                task_id=task_id,
                chat_id=request.chat_id,
                session_id=session_id,
                provider=run_provider,
                description=request.text[:100],
            )

        try:
            include_agents_instructions = request.include_agents_instructions
            if include_agents_instructions is None:
                include_agents_instructions = request.session_thread_id is None and run_provider == "lite"

            bridge = SessionProgressBridge(
                storage=self._storage,
                progress_handler=self._progress,
                messenger=self._messenger,
                chat_id=request.chat_id,
                run_provider=run_provider,
                request=request,
                summarizer=self._summarizer,
            )

            # 创建hooks列表
            hooks = []
            if self._task_registry and task:
                from daimon.agent.hooks import InterventionHook

                intervention_hook = InterventionHook(
                    task_id=task.task_id,
                    task_registry=self._task_registry,
                    check_interval=0.1,  # 100ms 检查间隔，更快响应取消请求
                )
                hooks.append(intervention_hook)

            try:
                prompt = await self._prompt_builder.build(
                    request.text,
                    request.attachments,
                    include_agents_instructions=include_agents_instructions,
                )
                result = await self._agent.run(
                    prompt,
                    session_id=request.session_thread_id,
                    progress_callback=bridge.handle,
                    provider=run_provider,
                    hooks=hooks,
                    warm_session=request.warm_session and run_provider == "claude",
                )
            except SessionCorruptedError as exc:
                logger.warning("Corrupted session detected for chat_id={}: {}", request.chat_id, exc)
                await self._messenger.send_markdown(
                    request.chat_id,
                    request.corrupted_session_message,
                    with_session_prefix=False,
                    session_id=request.response_session_id,
                    thread_id=request.response_thread_id,
                )
                return False
            except CodexTimeoutError:
                logger.warning("Agent execution timed out provider={} chat_id={}", run_provider, request.chat_id)
                session_record = bridge.session_record
                await self._messenger.send_markdown(
                    request.chat_id,
                    request.timeout_message,
                    with_session_prefix=bool(session_record),
                    session_id=session_record.session_id if session_record else request.response_session_id,
                    thread_id=session_record.thread_id if session_record else request.response_thread_id,
                )
                return False
            except CopilotTimeoutError:
                logger.warning("Agent execution timed out provider={} chat_id={}", run_provider, request.chat_id)
                session_record = bridge.session_record
                await self._messenger.send_markdown(
                    request.chat_id,
                    request.timeout_message,
                    with_session_prefix=bool(session_record),
                    session_id=session_record.session_id if session_record else request.response_session_id,
                    thread_id=session_record.thread_id if session_record else request.response_thread_id,
                )
                return False
            except CodexProcessError as exc:
                logger.exception("Agent execution failed provider={} chat_id={}", run_provider, request.chat_id)
                session_record = bridge.session_record
                await self._messenger.send_markdown(
                    request.chat_id,
                    f"{request.failure_message_prefix}{exc}",
                    with_session_prefix=bool(session_record),
                    session_id=session_record.session_id if session_record else request.response_session_id,
                    thread_id=session_record.thread_id if session_record else request.response_thread_id,
                )
                return False
            except CopilotProcessError as exc:
                logger.exception("Agent execution failed provider={} chat_id={}", run_provider, request.chat_id)
                session_record = bridge.session_record
                await self._messenger.send_markdown(
                    request.chat_id,
                    f"{request.failure_message_prefix}{exc}",
                    with_session_prefix=bool(session_record),
                    session_id=session_record.session_id if session_record else request.response_session_id,
                    thread_id=session_record.thread_id if session_record else request.response_thread_id,
                )
                return False
            except Exception as exc:
                # 检查是否是取消操作
                if "任务已取消" in str(exc):
                    await self._messenger.send_message(
                        request.chat_id,
                        "✅ 任务已取消",
                        with_session_prefix=False,
                    )
                    return False
                raise

            await bridge.finalize(result.thread_id)
            session_id, thread_id = bridge.response_context()

            if result.media:
                await self._messenger.send_media(
                    request.chat_id,
                    result.media,
                    session_id=session_id,
                    thread_id=thread_id,
                )

            response_text = result.response_text.strip() if result.response_text else "(无可用回复)"
            await self._messenger.send_markdown(
                request.chat_id,
                response_text,
                with_session_prefix=request.with_session_prefix,
                session_id=session_id,
                thread_id=thread_id,
                provider=run_provider,
                tts_hint=bool(result.tts_text),
                tts_text=result.tts_text,
            )
            return True
        finally:
            # 注销任务
            if self._task_registry and task:
                await self._task_registry.unregister_task(task_id)

    async def _resolve_provider(self, request: ExecutionRequest) -> str | None:
        run_provider = self._agent.resolve_with_fallback(*request.provider_candidates)
        raw_requested = (request.requested_provider or "").strip().lower()
        if raw_requested and raw_requested != run_provider:
            if request.reject_invalid_provider:
                await self._messenger.send_markdown(
                    request.chat_id,
                    request.invalid_provider_message or "后端无效。",
                    with_session_prefix=False,
                )
                return None
            logger.warning(
                "Invalid requested provider '{}' for chat_id={}; fallback to '{}'",
                request.requested_provider,
                request.chat_id,
                run_provider,
            )
        return run_provider


def build_task_start_message(record: Any, _text: str, provider: str) -> str:
    return f"会话 `{record.session_id}` 已创建（后端：`{provider}`），开始执行任务。"


def build_task_completion_message(record: Any, provider: str) -> str:
    return f"会话 `{record.session_id}` 已创建（后端：`{provider}`），任务已完成。"


def build_trigger_start_message(record: Any, text: str, _provider: str) -> str:
    content = text.strip() or "(无内容)"
    return "\n".join(
        [
            "触发任务已启动。",
            f"会话: `{record.session_id}`",
            f"内容: {content}",
        ]
    )
