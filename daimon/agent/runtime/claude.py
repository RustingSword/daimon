from __future__ import annotations

import asyncio
import shutil
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

from claude_agent_sdk import ClaudeAgentOptions, query
from claude_agent_sdk.types import AssistantMessage, ResultMessage
from loguru import logger

from daimon.agent.claude_adapter import ClaudeCodexEventAdapter
from daimon.agent.claude_env import build_env_config
from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.runtime import HookAction, HookContext, ProviderHook
from daimon.agent.runtime.process_utils import find_claude_process_by_session, kill_process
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
        recovery_attempt = 0

        env_config = build_env_config(self._config.workspace_dir)
        cli_path = shutil.which("claude")
        logger.info(
            "ClaudeAgent: start session_id={} prompt={}",
            session_id or "-",
            self._adapter.compact_for_log(self._adapter.extract_user_message_for_log(prompt)),
        )

        resume_session = self._resolve_resume_session(session_id)
        current_prompt = prompt

        while True:
            options = ClaudeAgentOptions(
                cwd=str(Path(self._config.workspace_dir).expanduser()),
                model=self._config.claude_model,
                fallback_model=self._config.claude_fallback_model,
                permission_mode="bypassPermissions",
                env=env_config,
                resume=resume_session,
                cli_path=cli_path,
                setting_sources=["user", "project"],
                include_partial_messages=False,
            )

            if resume_session and not session_started:
                actual_session_id = resume_session
                session_started = True
                session_start_event = {"type": "thread.started", "thread_id": actual_session_id}
                await self._emit_progress_event(events, progress_callback, session_start_event)
                logger.debug("ClaudeAgent: resumed session_id={}", actual_session_id)

            hooks = [factory() for factory in self._hook_factories]
            stream = query(prompt=current_prompt, options=options)
            interrupt_requested = False
            next_prompt: str | None = None
            terminal_result_text: str | None = None

            try:
                async for message in stream:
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
                        current_prompt=current_prompt,
                        session_id=actual_session_id or resume_session,
                        attempt=recovery_attempt,
                    )
                    for event in self._adapter.normalized_events(message):
                        actions = []
                        for hook in hooks:
                            actions.extend(hook.on_event(event, hook_context))
                        interrupt_requested, next_prompt, terminal_result_text = await self._apply_hook_actions(
                            actions,
                            events,
                            progress_callback,
                            interrupt_requested=interrupt_requested,
                            next_prompt=next_prompt,
                            terminal_result_text=terminal_result_text,
                            result_text_parts=result_text_parts,
                        )
                        if interrupt_requested or terminal_result_text is not None:
                            break

                    if interrupt_requested or terminal_result_text is not None:
                        break

                    for codex_event in self._adapter.convert_to_codex_events(message):
                        await self._emit_progress_event(events, progress_callback, codex_event)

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

            except Exception as error:
                logger.exception("Error in Claude Agent SDK")
                error_details = str(error)
                if hasattr(error, "__cause__") and error.__cause__:
                    error_details += f"\nCause: {error.__cause__}"
                if hasattr(error, "stderr"):
                    error_details += f"\nStderr: {error.stderr}"
                result_text_parts.append(f"Claude Agent SDK Error: {error_details}")
                break
            finally:
                if (interrupt_requested or terminal_result_text is not None) and hasattr(stream, "aclose"):
                    with suppress(Exception):
                        await stream.aclose()

            if terminal_result_text is not None:
                result_text_parts.append(terminal_result_text)
                break

            if not interrupt_requested:
                break

            target_session_id = actual_session_id or resume_session
            if not next_prompt or not target_session_id:
                break

            recovery_attempt += 1
            resume_session = self._resolve_resume_session(target_session_id, require_file=False)
            if not resume_session:
                break

            # 在 auto resume 之前，先终止旧的 Claude 进程
            old_pid = find_claude_process_by_session(resume_session, self._config.workspace_dir)
            if old_pid:
                logger.info(
                    "ClaudeAgent: killing old Claude process before auto resume pid={} session_id={}",
                    old_pid,
                    resume_session,
                )
                kill_process(old_pid, force=True)
                # 等待进程清理
                await asyncio.sleep(0.5)
            else:
                logger.debug("ClaudeAgent: no old process found for session_id={}", resume_session)

            current_prompt = next_prompt
            logger.info(
                "ClaudeAgent: auto resume after hook recovery session_id={} prompt={}",
                resume_session,
                self._adapter.compact_for_log(current_prompt),
            )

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

    async def _apply_hook_actions(
        self,
        actions: list[HookAction],
        events: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
        *,
        interrupt_requested: bool,
        next_prompt: str | None,
        terminal_result_text: str | None,
        result_text_parts: list[str],
    ) -> tuple[bool, str | None, str | None]:
        for action in actions:
            if action.type == "emit_progress":
                event = action.payload.get("event")
                if isinstance(event, dict):
                    await self._emit_progress_event(events, progress_callback, event)
                continue
            if action.type == "append_result_text":
                text = action.payload.get("text")
                if isinstance(text, str) and text:
                    result_text_parts.append(text)
                continue
            if action.type == "resume_with_prompt":
                prompt = action.payload.get("prompt")
                if isinstance(prompt, str) and prompt:
                    next_prompt = prompt
                    interrupt_requested = True
                continue
            if action.type == "interrupt_current_run":
                interrupt_requested = True
                continue
            if action.type == "fail_run":
                text = action.payload.get("text")
                if isinstance(text, str) and text:
                    terminal_result_text = text
                interrupt_requested = True
        return interrupt_requested, next_prompt, terminal_result_text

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
