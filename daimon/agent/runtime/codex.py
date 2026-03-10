from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Iterable

from loguru import logger

from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.runtime import HookAction, HookContext, ProviderHook
from daimon.agent.runtime.base import normalize_codex_like_event
from daimon.config import AgentConfig

HookFactory = Callable[[], ProviderHook]


class CodexError(RuntimeError):
    pass


class CodexTimeoutError(CodexError):
    pass


class CodexProcessError(CodexError):
    pass


class CodexRuntime:
    def __init__(self, config: AgentConfig, hook_factories: list[HookFactory] | None = None) -> None:
        self._config = config
        self._hook_factories = list(hook_factories or [])

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> AgentResult:
        last_error: Exception | None = None
        for attempt in range(self._config.max_retries + 1):
            try:
                return await self._run_once(
                    prompt,
                    session_id=session_id,
                    progress_callback=progress_callback,
                    attempt=attempt,
                )
            except CodexTimeoutError as exc:
                last_error = exc
                if attempt >= self._config.max_retries:
                    raise
                await asyncio.sleep(self._backoff(attempt))
            except CodexProcessError as exc:
                last_error = exc
                if attempt >= self._config.max_retries:
                    raise
                await asyncio.sleep(self._backoff(attempt))
        raise CodexError("Codex execution failed") from last_error

    async def _run_once(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        attempt: int = 0,
    ) -> AgentResult:
        cmd = self._build_command(prompt, session_id)
        hooks = [factory() for factory in self._hook_factories]

        logger.info("Running Codex CLI: session_id={} prompt={}", session_id or "-", prompt)
        logger.debug("Codex CLI command: {}", " ".join(cmd))
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=_expand_user(self._config.workspace_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        events: list[dict[str, Any]] = []
        stderr_lines: list[str] = []
        stdout_task = asyncio.create_task(
            self._read_stdout_with_callback(
                proc.stdout,
                events,
                progress_callback,
                hooks=hooks,
                hook_context=HookContext(
                    provider="codex",
                    current_prompt=prompt,
                    session_id=session_id,
                    attempt=attempt,
                ),
            )
        )
        stderr_task = asyncio.create_task(self._read_stderr(proc.stderr, stderr_lines))
        try:
            await asyncio.wait_for(
                asyncio.gather(stdout_task, stderr_task, proc.wait()),
                timeout=self._config.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            stdout_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            raise CodexTimeoutError("Codex timed out") from exc

        stderr_text = "\n".join(stderr_lines).strip()
        if stderr_text:
            logger.warning("Codex stderr: {}", stderr_text)

        thread_id = extract_thread_id(events)
        response_text = extract_response_text(events)

        if proc.returncode != 0:
            raise CodexProcessError(f"Codex exited with code {proc.returncode}: {stderr_text}")

        return AgentResult(
            session_id=thread_id,
            response_text=response_text,
            events=events,
            media=[],
            tts_text=None,
        )

    async def _read_stdout_with_callback(
        self,
        stdout: asyncio.StreamReader | None,
        events: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
        *,
        hooks: list[ProviderHook] | None = None,
        hook_context: HookContext | None = None,
    ) -> None:
        if not stdout:
            return

        buffer = b""
        while True:
            chunk = await stdout.read(8192)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line_str = line.decode(errors="ignore").strip()
                if not line_str:
                    continue
                await self._consume_stdout_line(
                    line_str,
                    events,
                    progress_callback,
                    hooks=hooks or [],
                    hook_context=hook_context,
                )

        tail = buffer.decode(errors="ignore").strip()
        if tail:
            await self._consume_stdout_line(
                tail,
                events,
                progress_callback,
                hooks=hooks or [],
                hook_context=hook_context,
            )

    async def _consume_stdout_line(
        self,
        line_str: str,
        events: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
        *,
        hooks: list[ProviderHook],
        hook_context: HookContext | None,
    ) -> None:
        try:
            event = json.loads(line_str)
        except json.JSONDecodeError:
            logger.debug("Skipping non-JSON line: {}", line_str)
            return

        events.append(event)
        if hook_context is not None:
            for normalized in normalize_codex_like_event("codex", event):
                for hook in hooks:
                    for action in hook.on_event(normalized, hook_context):
                        await self._apply_hook_action(action, progress_callback)

        if progress_callback:
            try:
                await progress_callback(event)
            except Exception:
                logger.exception("Error in progress callback")

    async def _apply_hook_action(
        self,
        action: HookAction,
        progress_callback: ProgressCallback | None,
    ) -> None:
        if action.type != "emit_progress":
            return
        event = action.payload.get("event")
        if progress_callback and isinstance(event, dict):
            await progress_callback(event)

    async def _read_stderr(self, stderr: asyncio.StreamReader | None, lines: list[str]) -> None:
        if not stderr:
            return
        while True:
            line = await stderr.readline()
            if not line:
                break
            lines.append(line.decode(errors="ignore"))

    def _backoff(self, attempt: int) -> float:
        return self._config.retry_backoff_seconds * (2**attempt)

    def _build_command(self, prompt: str, session_id: str | None) -> list[str]:
        cmd = [
            self._config.codex_exec_path,
            "exec",
            "--json",
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        if session_id:
            cmd.extend(["resume", session_id])
        cmd.append(prompt)
        return cmd


def _expand_user(path: str) -> str:
    return str(_path(path))


def _path(path: str):
    from pathlib import Path

    return Path(path).expanduser()


def extract_thread_id(events: Iterable[dict[str, Any]]) -> str | None:
    for event in events:
        if event.get("type") == "thread.started":
            thread_id = event.get("thread_id")
            if thread_id:
                return str(thread_id)
    return None


def extract_response_text(events: Iterable[dict[str, Any]]) -> str:
    done_chunks: list[str] = []
    delta_chunks: list[str] = []
    last_agent_message = ""
    for event in events:
        event_type = event.get("type")
        if event_type == "response.output_text.done":
            text = coerce_text(event.get("text"))
            if text:
                done_chunks.append(text)
            continue
        if event_type == "response.output_text.delta":
            text = coerce_text(event.get("delta"))
            if text:
                delta_chunks.append(text)
            continue
        if event_type == "item.completed":
            item = event.get("item") or {}
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = coerce_text(item.get("text"))
                if text:
                    last_agent_message = text
    if done_chunks:
        return "".join(done_chunks).strip()
    if delta_chunks:
        return "".join(delta_chunks).strip()
    return last_agent_message.strip()


def coerce_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("text") or value.get("content")
        if isinstance(inner, str):
            return inner
    if isinstance(value, list):
        parts = [item.get("text") for item in value if isinstance(item, dict) and item.get("text")]
        return "".join(parts)
    return ""
