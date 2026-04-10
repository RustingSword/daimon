from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

from loguru import logger

from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.runtime import HookAction, HookContext, ProviderHook
from daimon.agent.runtime.base import normalize_codex_like_event
from daimon.config import AgentConfig

HookFactory = Callable[[], ProviderHook]


class CopilotError(RuntimeError):
    pass


class CopilotTimeoutError(CopilotError):
    pass


class CopilotProcessError(CopilotError):
    pass


class CopilotRuntime:
    """Runtime that wraps the GitHub Copilot CLI in non-interactive JSON mode."""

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
            except CopilotTimeoutError as exc:
                last_error = exc
                if attempt >= self._config.max_retries:
                    raise
                await asyncio.sleep(self._backoff(attempt))
            except CopilotProcessError as exc:
                last_error = exc
                if attempt >= self._config.max_retries:
                    raise
                await asyncio.sleep(self._backoff(attempt))
        raise CopilotError("Copilot execution failed") from last_error

    async def _run_once(
        self,
        prompt: str,
        session_id: str | None = None,
        progress_callback: ProgressCallback | None = None,
        attempt: int = 0,
    ) -> AgentResult:
        cmd = self._build_command(prompt, session_id)
        hooks = [factory() for factory in self._hook_factories]

        logger.info("Running Copilot CLI: session_id={} prompt={}", session_id or "-", prompt[:100])
        logger.debug("Copilot CLI command: {}", " ".join(cmd))

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        raw_events: list[dict[str, Any]] = []
        session_id_holder: list[str | None] = [None]
        response_text_holder: list[str] = [""]
        stderr_lines: list[str] = []

        hook_context = HookContext(
            provider="copilot",
            current_prompt=prompt,
            session_id=session_id,
            attempt=attempt,
        )

        # 任务开始时发送 thread.started 事件，让 daimon 创建会话记录
        initial_thread_id = session_id or "copilot-pending"
        if progress_callback:
            initial_event = {"type": "thread.started", "thread_id": initial_thread_id}
            await progress_callback(initial_event)

        stdout_task = asyncio.create_task(
            self._read_stdout(
                proc.stdout,
                raw_events,
                session_id_holder,
                response_text_holder,
                progress_callback,
                initial_thread_id,
                hooks=hooks,
                hook_context=hook_context,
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
            raise CopilotTimeoutError("Copilot timed out") from exc

        stderr_text = "\n".join(stderr_lines).strip()
        if stderr_text:
            logger.warning("Copilot stderr: {}", stderr_text)

        if proc.returncode != 0:
            raise CopilotProcessError(f"Copilot exited with code {proc.returncode}: {stderr_text}")

        return AgentResult(
            session_id=session_id_holder[0],
            response_text=response_text_holder[0],
            events=raw_events,
            media=[],
            tts_text=None,
        )

    async def _read_stdout(
        self,
        stdout: asyncio.StreamReader | None,
        raw_events: list[dict[str, Any]],
        session_id_holder: list[str | None],
        response_text_holder: list[str],
        progress_callback: ProgressCallback | None,
        initial_thread_id: str | None = None,
        *,
        hooks: list[ProviderHook],
        hook_context: HookContext | None,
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
                if line_str:
                    await self._process_line(
                        line_str,
                        raw_events,
                        session_id_holder,
                        response_text_holder,
                        progress_callback,
                        hooks=hooks,
                        hook_context=hook_context,
                    )

        tail = buffer.decode(errors="ignore").strip()
        if tail:
            await self._process_line(
                tail,
                raw_events,
                session_id_holder,
                response_text_holder,
                progress_callback,
                initial_thread_id,
                hooks=hooks,
                hook_context=hook_context,
            )

    async def _process_line(
        self,
        line_str: str,
        raw_events: list[dict[str, Any]],
        session_id_holder: list[str | None],
        response_text_holder: list[str],
        progress_callback: ProgressCallback | None,
        initial_thread_id: str | None = None,
        *,
        hooks: list[ProviderHook],
        hook_context: HookContext | None,
    ) -> None:
        try:
            event = json.loads(line_str)
        except json.JSONDecodeError:
            logger.debug("Skipping non-JSON line: {}", line_str[:200])
            return

        raw_events.append(event)

        translated = list(
            _translate_event(event, session_id_holder, response_text_holder, initial_thread_id)
        )

        for codex_event in translated:
            if hook_context is not None:
                for normalized in normalize_codex_like_event("copilot", codex_event):
                    for hook in hooks:
                        for action in hook.on_event(normalized, hook_context):
                            await self._apply_hook_action(action, progress_callback)

            if progress_callback:
                try:
                    await progress_callback(codex_event)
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
            try:
                await progress_callback(event)
            except Exception:
                logger.exception("Error in progress callback (hook action)")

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
            self._config.copilot_exec_path,
            "--output-format", "json",
            "--allow-all",
            "--model", self._config.copilot_model,
            "--effort", self._config.copilot_effort,
            "--no-auto-update",
        ]
        if session_id:
            cmd.append(f"--resume={session_id}")
        cmd.extend(["-p", prompt])
        return cmd


def _translate_event(
    event: dict[str, Any],
    session_id_holder: list[str | None],
    response_text_holder: list[str],
    initial_thread_id: str | None = None,
) -> list[dict[str, Any]]:
    """Translate a raw copilot event to zero or more codex-compatible events."""
    event_type = event.get("type")
    data = event.get("data") or {}
    translated: list[dict[str, Any]] = []

    if event_type == "assistant.message_delta":
        delta = data.get("deltaContent", "")
        if delta:
            translated.append({"type": "response.output_text.delta", "delta": delta})
        return translated

    if event_type == "assistant.reasoning":
        # 旧格式：完整 reasoning 内容
        content = data.get("content", "")
        if content:
            translated.append({
                "type": "item.completed",
                "item": {"type": "reasoning", "text": content},
            })
        return translated

    if event_type == "assistant.reasoning_delta":
        # 忽略 reasoning 增量消息，只等待最终的 assistant.reasoning 完整消息
        return translated

    if event_type == "assistant.message":
        content = data.get("content", "")
        tool_requests = data.get("toolRequests") or []

        # 处理工具调用请求
        for tool_req in tool_requests:
            name = tool_req.get("name", "")
            args = tool_req.get("arguments") or {}
            intention = tool_req.get("intentionSummary") or tool_req.get("toolTitle") or ""
            if name and name != "report_intent":
                translated.append({
                    "type": "item.completed",
                    "item": {
                        "type": "tool_use",
                        "name": name,
                        "input": args,
                        "intention": intention,
                    },
                })

        # 处理内容响应：即使有 toolRequests，也应输出最终的 content
        # Copilot 的 assistant.message 可能同时包含 toolRequests 和 content
        if content:
            response_text_holder[0] = content
            translated.append({
                "type": "item.completed",
                "item": {"type": "agent_message", "text": content},
            })
            # 检查是否是最终回复（有 toolRequests 列表说明是中间过程，content 是最终回复）
            if not tool_requests:
                translated.append({"type": "response.output_text.done", "text": content})

        return translated

    if event_type == "tool.execution_start":
        # 工具开始执行
        tool_name = data.get("toolName", "")
        tool_call_id = data.get("toolCallId", "")
        if tool_name:
            translated.append({
                "type": "item.completed",
                "item": {
                    "type": "tool_use",
                    "name": tool_name,
                    "input": data.get("arguments", {}),
                    "intention": f"executing: {tool_name}",
                },
            })
        return translated

    if event_type == "tool.execution_complete":
        # 工具执行完成
        tool_name = data.get("toolName", "")
        success = data.get("success", True)
        result = data.get("result", {})
        if success and result:
            result_content = result.get("content", "")
            if result_content:
                translated.append({
                    "type": "item.completed",
                    "item": {
                        "type": "tool_result",
                        "name": tool_name,
                        "output": result_content,
                    },
                })
        return translated

    if event_type == "result":
        copilot_session_id = event.get("sessionId")
        if copilot_session_id:
            session_id_holder[0] = str(copilot_session_id)
            # 如果之前发送了临时 thread_id，用 thread.updated 更新
            if initial_thread_id and initial_thread_id != str(copilot_session_id):
                translated.append({
                    "type": "thread.updated",
                    "old_thread_id": initial_thread_id,
                    "new_thread_id": str(copilot_session_id),
                })
            else:
                # 没有临时 thread_id，直接发送 thread.started
                translated.append({
                    "type": "thread.started",
                    "thread_id": str(copilot_session_id),
                })
        return translated

    return translated
