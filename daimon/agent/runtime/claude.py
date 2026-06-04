from __future__ import annotations

import asyncio
import shutil
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
from claude_agent_sdk.types import AssistantMessage, ResultMessage, ToolUseBlock
from loguru import logger

from daimon.agent.claude_adapter import ClaudeCodexEventAdapter
from daimon.agent.claude_env import build_env_config
from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.runtime import HookContext, ProviderHook
from daimon.config import AgentConfig

HookFactory = Callable[[], ProviderHook]
FINAL_ASSISTANT_RESULT_GRACE_SECONDS = 15.0


class ClaudeConversation:
    def __init__(
        self,
        config: AgentConfig,
        adapter: ClaudeCodexEventAdapter,
        hook_factories: list[HookFactory] | None = None,
        *,
        session_id: str | None = None,
    ) -> None:
        self._config = config
        self._adapter = adapter
        self._hook_factories = list(hook_factories or [])
        self._session_id = session_id
        self._client: ClaudeSDKClient | None = None
        self._resume_session: str | None = None

    @property
    def session_id(self) -> str | None:
        return self._session_id

    async def run_turn(
        self,
        prompt: str,
        *,
        progress_callback: ProgressCallback | None = None,
        hooks: list[ProviderHook] | None = None,
    ) -> tuple[AgentResult, bool]:
        events: list[dict[str, Any]] = []
        assistant_text_parts: list[str] = []
        result_text_parts: list[str] = []
        actual_session_id = self._session_id if self._client is not None else None
        session_started = False
        pending_turns = 1
        terminal_result_text: str | None = None
        reusable = True

        logger.info(
            "ClaudeAgent: start session_id={} model={} prompt={}",
            self._session_id or "-",
            self._config.claude_model,
            self._adapter.compact_for_log(self._adapter.extract_user_message_for_log(prompt)),
        )

        try:
            client = await self._ensure_client()

            query_session_id = self._session_id or "default"
            await client.query(prompt, session_id=query_session_id)

            if self._resume_session and not session_started:
                actual_session_id = self._resume_session
                session_started = True
                session_start_event = {"type": "thread.started", "thread_id": actual_session_id}
                await self._emit_progress_event(events, progress_callback, session_start_event)
                logger.debug("ClaudeAgent: resumed session_id={}", actual_session_id)

            active_hooks = [factory() for factory in self._hook_factories]
            if hooks:
                active_hooks.extend(hooks)

            message_iter = client.receive_messages().__aiter__()
            waiting_for_result_after_final_assistant = False
            while True:
                try:
                    if waiting_for_result_after_final_assistant:
                        message = await asyncio.wait_for(
                            message_iter.__anext__(),
                            timeout=FINAL_ASSISTANT_RESULT_GRACE_SECONDS,
                        )
                    else:
                        message = await message_iter.__anext__()
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    logger.warning(
                        "ClaudeAgent: no ResultMessage after final assistant message; "
                        "treating assistant text as complete session_id={}",
                        actual_session_id or self._session_id or self._resume_session,
                    )
                    break

                waiting_for_result_after_final_assistant = False
                message_session_id = self._adapter.extract_session_id(message)
                if message_session_id and not session_started:
                    actual_session_id = message_session_id
                    session_started = True
                    session_start_event = {"type": "thread.started", "thread_id": actual_session_id}
                    await self._emit_progress_event(events, progress_callback, session_start_event)
                    logger.info("ClaudeAgent: session started session_id={}", actual_session_id)
                elif message_session_id:
                    actual_session_id = message_session_id

                if actual_session_id:
                    self._session_id = actual_session_id

                hook_context = HookContext(
                    provider="claude",
                    current_prompt=prompt,
                    session_id=actual_session_id or self._resume_session,
                    attempt=0,
                )

                should_break = False
                for event in self._adapter.normalized_events(message):
                    actions = []
                    for hook in active_hooks:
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
                                await client.query(
                                    steer_prompt,
                                    session_id=actual_session_id or self._session_id or "default",
                                )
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
                    if self._client:
                        with suppress(Exception):
                            await self._client.interrupt()
                    break

                for codex_event in self._adapter.convert_to_codex_events(message):
                    await self._emit_progress_event(events, progress_callback, codex_event)

                if isinstance(message, ResultMessage) and isinstance(message.result, str):
                    result_text_parts.append(message.result)
                elif isinstance(message, AssistantMessage):
                    assistant_text = self._adapter.assistant_text(message)
                    if assistant_text:
                        assistant_text_parts.append(assistant_text)
                    if self._is_final_assistant_candidate(message):
                        waiting_for_result_after_final_assistant = True
                else:
                    message_dict = self._adapter.message_to_dict(message)
                    if message_dict.get("type") == "text":
                        text = message_dict.get("text", "")
                        if text:
                            assistant_text_parts.append(text)

                if isinstance(message, ResultMessage):
                    pending_turns -= 1
                    if pending_turns <= 0:
                        break

        except asyncio.CancelledError:
            reusable = False
            if self._client:
                with suppress(Exception):
                    await self._client.interrupt()
            raise
        except Exception as error:
            reusable = False
            logger.exception("Error in Claude Agent SDK")
            error_details = str(error)
            if hasattr(error, "__cause__") and error.__cause__:
                error_details += f"\nCause: {error.__cause__}"
            if hasattr(error, "stderr"):
                error_details += f"\nStderr: {error.stderr}"
            result_text_parts.append(f"Claude Agent SDK Error: {error_details}")

        if terminal_result_text is not None:
            result_text_parts.append(terminal_result_text)

        response_text = "".join(result_text_parts).strip() or "".join(assistant_text_parts).strip()
        return (
            AgentResult(
                session_id=actual_session_id,
                response_text=response_text,
                events=events,
                media=[],
                tts_text=None,
            ),
            reusable,
        )

    def _is_final_assistant_candidate(self, message: AssistantMessage) -> bool:
        has_text = bool(self._adapter.assistant_text(message).strip())
        has_tool_use = any(isinstance(block, ToolUseBlock) for block in message.content)
        return has_text and not has_tool_use

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is None:
            return
        try:
            await asyncio.wait_for(client.disconnect(), timeout=10.0)
        except BaseException:
            pass
        # Ensure transport is always closed even if disconnect() failed.
        # SDK's Query.close() can skip transport.close() when its task group
        # __aexit__ raises a non-CancelledError (e.g. BrokenPipeError from
        # _handle_control_request). An unclosed stdout pipe fd left in the
        # epoll set causes the asyncio event loop to busy-spin on POLLHUP.
        transport = getattr(client, "_transport", None)
        if transport is not None:
            with suppress(BaseException):
                await transport.close()

    async def _ensure_client(self) -> ClaudeSDKClient:
        if self._client is not None:
            return self._client

        self._resume_session = self._resolve_resume_session(self._session_id)
        env_config = build_env_config(self._config.workspace_dir)
        cli_path = shutil.which("claude")
        options = ClaudeAgentOptions(
            cwd=str(Path(self._config.workspace_dir).expanduser()),
            model=self._config.claude_model,
            fallback_model=self._config.claude_fallback_model,
            permission_mode="bypassPermissions",
            env=env_config,
            resume=self._resume_session,
            cli_path=cli_path,
            setting_sources=["user", "project"],
        )
        client = ClaudeSDKClient(options)
        self._client = client  # Store before connect so close() can clean up on failure
        await client.connect()
        return client

    async def _emit_progress_event(
        self,
        events: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
        event: dict[str, Any],
    ) -> None:
        events.append(event)
        if progress_callback:
            await progress_callback(event)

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

    def create_conversation(self, session_id: str | None = None) -> ClaudeConversation:
        return ClaudeConversation(
            self._config,
            self._adapter,
            self._hook_factories,
            session_id=session_id,
        )

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        hooks: list[ProviderHook] | None = None,
    ) -> AgentResult:
        conversation = self.create_conversation(session_id=session_id)
        try:
            result, _reusable = await conversation.run_turn(
                prompt,
                progress_callback=progress_callback,
                hooks=hooks,
            )
            return result
        finally:
            await conversation.close()
