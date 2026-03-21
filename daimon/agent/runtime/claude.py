from __future__ import annotations

import asyncio
import shutil
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
from claude_agent_sdk.types import AssistantMessage, ResultMessage
from loguru import logger

from daimon.agent.claude_adapter import ClaudeCodexEventAdapter
from daimon.agent.claude_env import build_env_config
from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.runtime import HookAction, HookContext, ProviderHook
from daimon.config import AgentConfig

HookFactory = Callable[[], ProviderHook]


class ClaudeRuntime:
    def __init__(
        self,
        config: AgentConfig,
        adapter: ClaudeCodexEventAdapter,
        hook_factories: list[HookFactory] | None = None,
    ) -> None:
        self._config = config
        self._adapter = adapter
        self._hook_factories = list(hook_factories or [])
        self._pool: dict[str, tuple[ClaudeSDKClient, float]] = {}
        self._cleanup_task: asyncio.Task[None] | None = None

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> AgentResult:
        events: list[dict[str, Any]] = []
        assistant_text_parts: list[str] = []
        result_text_parts: list[str] = []
        actual_session_id = session_id
        session_started = False
        resume_session: str | None = None
        reusable = True

        logger.info(
            "ClaudeAgent: start session_id={} model={} prompt={}",
            session_id or "-",
            self._config.claude_model,
            self._adapter.compact_for_log(self._adapter.extract_user_message_for_log(prompt)),
        )

        await self._pool_cleanup()
        pooled_client = self._pool_take(session_id)

        if pooled_client is not None:
            client = pooled_client
            session_started = True
            logger.debug("ClaudeAgent: reusing pooled client session_id={}", session_id)
        else:
            env_config = build_env_config(self._config.workspace_dir)
            cli_path = shutil.which("claude")
            resume_session = self._resolve_resume_session(session_id)
            options = ClaudeAgentOptions(
                cwd=str(Path(self._config.workspace_dir).expanduser()),
                model=self._config.claude_model,
                fallback_model=self._config.claude_fallback_model,
                permission_mode="bypassPermissions",
                env=env_config,
                resume=resume_session,
                cli_path=cli_path,
                setting_sources=["user", "project"],
            )
            client = ClaudeSDKClient(options)
        hooks = [factory() for factory in self._hook_factories]
        pending_turns = 1
        terminal_result_text: str | None = None

        try:
            if pooled_client is None:
                await client.connect()
            await client.query(prompt)

            if resume_session and not session_started:
                actual_session_id = resume_session
                session_started = True
                session_start_event = {"type": "thread.started", "thread_id": actual_session_id}
                await self._emit_progress_event(events, progress_callback, session_start_event)
                logger.debug("ClaudeAgent: resumed session_id={}", actual_session_id)

            hook_context = HookContext(
                provider="claude",
                current_prompt=prompt,
                session_id=actual_session_id or resume_session,
                attempt=0,
            )

            async for message in client.receive_messages():
                message_session_id = self._adapter.extract_session_id(message)
                if message_session_id and not session_started:
                    actual_session_id = message_session_id
                    session_started = True
                    session_start_event = {"type": "thread.started", "thread_id": actual_session_id}
                    await self._emit_progress_event(events, progress_callback, session_start_event)
                    logger.info("ClaudeAgent: session started session_id={}", actual_session_id)
                elif message_session_id:
                    actual_session_id = message_session_id

                hook_context = HookContext(
                    provider="claude",
                    current_prompt=prompt,
                    session_id=actual_session_id or resume_session,
                    attempt=0,
                )

                # Process hooks
                should_break = False
                for event in self._adapter.normalized_events(message):
                    actions = []
                    for hook in hooks:
                        actions.extend(hook.on_event(event, hook_context))
                    for action in actions:
                        if action.type == "resume_with_prompt":
                            steer_prompt = action.payload.get("prompt", "")
                            if steer_prompt:
                                logger.info(
                                    "ClaudeAgent: injecting steer message session_id={} prompt={}",
                                    actual_session_id,
                                    self._adapter.compact_for_log(steer_prompt),
                                )
                                await client.query(steer_prompt)
                                pending_turns += 1
                        elif action.type == "fail_run":
                            terminal_result_text = action.payload.get("text")
                            should_break = True
                            break
                        elif action.type == "emit_progress":
                            evt = action.payload.get("event")
                            if isinstance(evt, dict):
                                await self._emit_progress_event(events, progress_callback, evt)
                        elif action.type == "append_result_text":
                            text = action.payload.get("text")
                            if isinstance(text, str) and text:
                                result_text_parts.append(text)
                    if should_break:
                        break

                if should_break:
                    reusable = False
                    with suppress(Exception):
                        await client.interrupt()
                    break

                # Emit codex events
                for codex_event in self._adapter.convert_to_codex_events(message):
                    await self._emit_progress_event(events, progress_callback, codex_event)

                # Collect text
                if isinstance(message, ResultMessage) and isinstance(message.result, str):
                    result_text_parts.append(message.result)
                elif isinstance(message, AssistantMessage):
                    assistant_text = self._adapter.assistant_text(message)
                    if assistant_text:
                        assistant_text_parts.append(assistant_text)
                else:
                    message_dict = self._adapter.message_to_dict(message)
                    if message_dict.get("type") == "text":
                        text = message_dict.get("text", "")
                        if text:
                            assistant_text_parts.append(text)

                # Track turn completion
                if isinstance(message, ResultMessage):
                    pending_turns -= 1
                    if pending_turns <= 0:
                        break

        except Exception as error:
            reusable = False
            logger.exception("Error in Claude Agent SDK")
            error_details = str(error)
            if hasattr(error, "__cause__") and error.__cause__:
                error_details += f"\nCause: {error.__cause__}"
            if hasattr(error, "stderr"):
                error_details += f"\nStderr: {error.stderr}"
            result_text_parts.append(f"Claude Agent SDK Error: {error_details}")

        if reusable and actual_session_id:
            await self._pool_return(actual_session_id, client)
        else:
            with suppress(Exception):
                await client.disconnect()

        if terminal_result_text is not None:
            result_text_parts.append(terminal_result_text)

        response_text = "".join(result_text_parts).strip() or "".join(assistant_text_parts).strip()
        return AgentResult(
            session_id=actual_session_id,
            response_text=response_text,
            events=events,
            media=[],
            tts_text=None,
        )

    async def _emit_progress_event(
        self,
        events: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
        event: dict[str, Any],
    ) -> None:
        events.append(event)
        if progress_callback:
            await progress_callback(event)

    # ---- client pool (LRU, max 2) ----

    _POOL_MAX = 2
    _POOL_IDLE_SECS = 600

    def _pool_take(self, session_id: str | None) -> ClaudeSDKClient | None:
        if not session_id or session_id not in self._pool:
            return None
        client, _ = self._pool.pop(session_id)
        return client

    async def _pool_return(self, session_id: str, client: ClaudeSDKClient) -> None:
        while len(self._pool) >= self._POOL_MAX:
            oldest_key = next(iter(self._pool))
            evicted, _ = self._pool.pop(oldest_key)
            logger.debug("ClaudeAgent: evicting pooled client session_id={}", oldest_key)
            with suppress(Exception):
                await evicted.disconnect()
        self._pool[session_id] = (client, time.monotonic())
        logger.debug("ClaudeAgent: pooled client session_id={} pool_size={}", session_id, len(self._pool))
        self._ensure_cleanup_task()

    async def _pool_cleanup(self) -> None:
        now = time.monotonic()
        expired = [k for k, (_, ts) in self._pool.items() if now - ts > self._POOL_IDLE_SECS]
        for key in expired:
            client, _ = self._pool.pop(key)
            logger.debug("ClaudeAgent: idle-evicting pooled client session_id={}", key)
            with suppress(Exception):
                await client.disconnect()

    def _ensure_cleanup_task(self) -> None:
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._pool_cleanup_loop())

    async def _pool_cleanup_loop(self) -> None:
        while self._pool:
            await asyncio.sleep(60)
            await self._pool_cleanup()
        logger.debug("ClaudeAgent: pool empty, cleanup loop exiting")

    def _resolve_resume_session(self, session_id: str | None, require_file: bool = True) -> str | None:
        if not session_id:
            return None

        session_file = self._session_file_path(session_id)
        if session_file.exists():
            logger.info("ClaudeAgent: resume session_id={} file={}", session_id, session_file.name)
            return session_id

        if require_file:
            logger.warning("ClaudeAgent: session file not found, start new session session_id={}", session_id)
            return None

        logger.warning(
            "ClaudeAgent: resume session file not found yet, retrying with live session_id={}",
            session_id,
        )
        return session_id

    def _session_file_path(self, session_id: str) -> Path:
        workspace_path = Path(self._config.workspace_dir).expanduser().resolve()
        project_name = str(workspace_path).replace("/", "-")
        return Path.home() / ".claude" / "projects" / project_name / f"{session_id}.jsonl"
