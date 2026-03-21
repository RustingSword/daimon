"""LiteAgent - 基于 ReAct 的轻量级 AI Agent（OpenAI 兼容接口）"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from loguru import logger
from openai import AsyncOpenAI

from daimon.agent.provider import AgentResult, ProgressCallback
from daimon.agent.response_postprocessor import merge_media_items, merge_tts_texts
from daimon.agent.session import SessionCorruptedError, SessionManager
from daimon.agent.tools.base import AgentToolResult
from daimon.agent.tools.registry import AgentToolRegistry
from daimon.config import LiteAgentConfig


@dataclass(slots=True)
class _ReactLoopResult:
    final_text: str
    media: list[dict[str, Any]]
    tts_text: str | None


class LiteAgent:
    """轻量级 ReAct Agent（OpenAI 兼容接口）

    设计目标：
    - ReAct 多步推理：LLM 可连续多次调用工具后再输出最终答案
    - 多轮会话：按 session_id 持久化消息历史，支持上下文续聊
    - 兼容现有调用方式：保留 force_tool 的快速执行能力
    """

    def __init__(
        self,
        config: LiteAgentConfig,
        tool_registry: AgentToolRegistry,
        *,
        client: AsyncOpenAI | None = None,
        session_manager: SessionManager | None = None,
        is_lite_chat: bool = False,
    ):
        self.config = config
        self.client = client or AsyncOpenAI(
            api_key=config.openai_api_key or os.getenv("LITE_AGENT_API_KEY"),
            base_url=config.openai_base_url or os.getenv("LITE_AGENT_BASE_URL"),
        )
        self.tool_registry = tool_registry
        self.session_manager = session_manager or SessionManager("~/.daimon/lite_sessions")
        self.is_lite_chat = is_lite_chat
        self.system_prompt = self._build_system_prompt()

    async def run(
        self,
        prompt: str,
        session_id: str | None = None,
        force_tool: str | None = None,
        progress_callback: ProgressCallback | None = None,
        get_pending_steers: Callable[[], list[str]] | None = None,
    ) -> AgentResult:
        """执行任务（支持 ReAct 多步推理和多轮会话）"""
        from daimon.agent.runtime.lite import ResumeWithPrompt, RunFailed

        current_session_id = session_id or str(uuid4())
        current_prompt = prompt
        max_resumes = 5

        for resume_count in range(max_resumes):
            try:
                history = self._load_session_history(current_session_id)
                user_message = self._extract_user_message_for_log(current_prompt)
                mode = f"force:{force_tool}" if force_tool else "react"
                if not self.is_lite_chat:
                    logger.info(
                        "LiteAgent: start mode={} session_id={} user_message={}",
                        mode,
                        current_session_id,
                        self._compact_for_log(user_message),
                    )

                if progress_callback:
                    await progress_callback({"type": "thread.started", "thread_id": current_session_id})

                # 强制工具模式：保留原有行为，但仍写入会话上下文
                if force_tool:
                    self._save_messages(current_session_id, [*history, {"role": "user", "content": current_prompt}])
                    result = await self._execute_forced_tool(force_tool, current_prompt, current_session_id, progress_callback)
                    self._save_messages(
                        current_session_id,
                        [
                            *history,
                            {"role": "user", "content": current_prompt},
                            {"role": "assistant", "content": result.response_text},
                        ],
                    )
                    return result

                messages: list[dict[str, Any]] = [
                    {"role": "system", "content": self.system_prompt},
                    *history,
                    {"role": "user", "content": current_prompt},
                ]
                messages = self._normalize_conversation(messages)
                self._save_messages(current_session_id, messages)

                react_result = await self._run_react_loop(
                    current_session_id, messages, progress_callback,
                    get_pending_steers=get_pending_steers,
                )
                final_text = react_result.final_text.strip() or "(无可用回复)"
                return AgentResult(
                    session_id=current_session_id,
                    response_text=final_text,
                    events=[],
                    media=list(react_result.media),
                    tts_text=react_result.tts_text,
                )

            except ResumeWithPrompt as e:
                # Legacy fallback: resume with new prompt
                if resume_count >= max_resumes - 1:
                    return AgentResult(
                        session_id=current_session_id,
                        response_text=f"任务已达到最大干预次数限制（{max_resumes}次）",
                        events=[],
                        media=[],
                        tts_text=None,
                    )
                current_prompt = e.prompt
                continue

            except RunFailed as e:
                # Graceful failure
                return AgentResult(
                    session_id=current_session_id,
                    response_text=e.text,
                    events=[],
                    media=[],
                    tts_text=None,
                )

            except asyncio.CancelledError:
                # Force killed
                return AgentResult(
                    session_id=current_session_id,
                    response_text="任务已被强制终止",
                    events=[],
                    media=[],
                    tts_text=None,
                )

            except SessionCorruptedError:
                raise

            except Exception as e:
                logger.exception("LiteAgent execution failed")
                return AgentResult(
                    session_id=current_session_id,
                    response_text=f"LiteAgent 执行失败: {str(e)}",
                    events=[],
                    media=[],
                    tts_text=None,
                )

        # Should never reach here
        return AgentResult(
            session_id=current_session_id,
            response_text="任务执行异常",
            events=[],
            media=[],
            tts_text=None,
        )

    async def _run_react_loop(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        progress_callback: ProgressCallback | None,
        *,
        get_pending_steers: Callable[[], list[str]] | None = None,
    ) -> _ReactLoopResult:
        """执行 ReAct 循环：Thought -> Action -> Observation -> ... -> Answer"""
        max_steps = max(1, int(self.config.react_max_steps))
        collected_media: list[dict[str, Any]] = []
        collected_tts_text: str | None = None

        for _ in range(max_steps):
            # Inject pending steer messages before next LLM call
            if get_pending_steers:
                for steer_text in get_pending_steers():
                    messages.append({"role": "user", "content": steer_text})
                    self._save_messages(session_id, messages)

            # 不同 OpenAI 兼容提供商对 tool-calling 轮次要求更严格，调用前做一次会话修复。
            messages[:] = self._normalize_conversation(messages)
            response = await self._create_chat_completion(messages)
            message = response.choices[0].message

            assistant_message = self._to_assistant_message(message)
            messages.append(assistant_message)
            self._save_messages(session_id, messages)

            tool_calls = assistant_message.get("tool_calls") or []
            if not tool_calls:
                return _ReactLoopResult(
                    final_text=self._extract_text_content(message.content).strip() or "(无可用回复)",
                    media=collected_media,
                    tts_text=collected_tts_text,
                )

            for tool_call in tool_calls:
                tool_name = tool_call["function"]["name"]
                tool_args = self._parse_tool_args(tool_call["function"].get("arguments"))

                if progress_callback:
                    await progress_callback(
                        {
                            "type": "item.completed",
                            "item": {
                                "type": "tool_use",
                                "name": tool_name,
                                "input": tool_args,
                            },
                        }
                    )

                observation, tool_media, tool_tts_text = await self._execute_tool_call(tool_name, tool_args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": observation,
                    }
                )
                collected_media = merge_media_items(collected_media, tool_media)
                collected_tts_text = merge_tts_texts(collected_tts_text, tool_tts_text)
                self._save_messages(session_id, messages)

        logger.warning("LiteAgent hit react_max_steps={} without final answer", max_steps)
        fallback = "抱歉，我在多步推理中达到步数上限，未能得出稳定结论。请换个问法或缩小任务范围。"
        messages.append({"role": "assistant", "content": fallback})
        self._save_messages(session_id, messages)
        return _ReactLoopResult(final_text=fallback, media=collected_media, tts_text=collected_tts_text)

    async def _create_chat_completion(self, messages: list[dict[str, Any]]):
        """调用 OpenAI Chat Completions（含 function calling）"""
        tools = self.tool_registry.to_openai_tools()
        model_messages = [self._to_model_message(msg) for msg in messages]
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": model_messages,
            "max_tokens": self.config.max_tokens,
            "temperature": self.config.temperature,
            "timeout": self.config.timeout_seconds,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        return await self.client.chat.completions.create(**kwargs)

    def _build_system_prompt(self) -> str:
        """构建 ReAct 系统提示"""
        return """你是 Daimon，一个智能私人助理。

你运行在 ReAct 模式下，请遵循：
1) 先理解用户目标，再决定是否调用工具。
2) 需要工具时可以连续多次调用，直到获得足够信息。
3) 工具返回内容可能包含错误信息，必须检查后再决定下一步。
4) 不要虚构工具执行结果；最终答复基于对话上下文和真实 observation。
5) 回答要简洁、可执行、直击问题。

可用工具：
- read / write / bash：基础文件与命令操作
- memory：检索/读取/写入 Daimon 记忆（若启用）
- execute_codex：复杂多文件代码任务
- execute_claude_code：Claude Code 专长任务（若启用）

会话恢复机制：
- execute_codex 和 execute_claude_code 工具返回结果中会包含 [tool_meta] session_id=<id> [/tool_meta]
- 如需在同一代码上下文中继续工作，请在下次调用时传入该 session_id
- 不传 session_id 会创建新会话，丢失之前的代码修改和上下文
- 示例：{"task": "添加单元测试", "session_id": "abc123"}
"""

    async def _execute_forced_tool(
        self,
        tool_name: str,
        prompt: str,
        session_id: str,
        progress_callback: ProgressCallback | None,
    ) -> AgentResult:
        """执行用户强制指定的工具"""
        tool = self.tool_registry.get_tool(tool_name)
        if not tool:
            return AgentResult(
                session_id=session_id,
                response_text=f"工具 {tool_name} 不存在",
                events=[],
                media=[],
                tts_text=None,
            )

        if progress_callback:
            await progress_callback(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "tool_use",
                        "name": tool_name,
                        "input": {"task": prompt},
                    },
                }
            )

        logger.info("LiteAgent: executing forced tool {}", tool_name)
        result = await tool.execute(task=prompt, session_id=session_id)
        return self._convert_tool_result(result, session_id)

    async def _execute_tool_call(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> tuple[str, list[dict[str, Any]], str | None]:
        """执行单次工具调用并返回 observation 文本和媒体/TTS sidecar"""
        tool = self.tool_registry.get_tool(tool_name)
        if not tool:
            return f"工具不存在: {tool_name}", [], None

        try:
            result = await tool.execute(**tool_args)
        except Exception as exc:  # noqa: BLE001 - 需要把异常转成 observation 给模型
            logger.exception("Tool {} execution failed", tool_name)
            return f"工具 {tool_name} 执行异常: {str(exc)}", [], None

        return self._format_observation(result), list(result.media), result.tts_text

    def _format_observation(self, result: AgentToolResult) -> str:
        """格式化工具 observation，包含 session_id 等元数据"""
        output = result.output or ""
        if result.success:
            text = output.strip() or "(工具执行成功，但没有返回内容)"
        else:
            detail = result.error or "未知错误"
            if output.strip():
                detail = f"{detail}\n{output.strip()}"
            text = f"工具执行失败: {detail}"

        # 在前面添加元数据（避免被截断时丢失）
        meta_parts = []
        if result.session_id:
            meta_parts.append(f"session_id={result.session_id}")

        if meta_parts:
            text = f"[tool_meta] {', '.join(meta_parts)} [/tool_meta]\n{text}"

        limit = max(200, int(self.config.max_observation_chars))
        if len(text) <= limit:
            return text
        return text[:limit] + "\n... (输出已截断)"

    def _convert_tool_result(self, tool_result: AgentToolResult, session_id: str) -> AgentResult:
        """将 AgentToolResult 转换为 AgentResult"""
        media = list(tool_result.media)
        tts_text = tool_result.tts_text

        if tool_result.success:
            return AgentResult(
                session_id=session_id,
                response_text=tool_result.output or "",
                events=[],
                media=media,
                tts_text=tts_text,
            )

        return AgentResult(
            session_id=session_id,
            response_text=f"工具执行失败: {tool_result.error}",
            events=[],
            media=media,
            tts_text=tts_text,
        )

    def _to_assistant_message(self, message: Any) -> dict[str, Any]:
        """把 OpenAI SDK message 对象转换为可持久化的 assistant 消息"""
        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": self._extract_text_content(getattr(message, "content", "")),
        }

        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls:
            assistant_message["tool_calls"] = [self._tool_call_to_dict(call) for call in tool_calls]

        return assistant_message

    def _tool_call_to_dict(self, tool_call: Any) -> dict[str, Any]:
        return {
            "id": str(getattr(tool_call, "id", "")),
            "type": "function",
            "function": {
                "name": str(getattr(tool_call.function, "name", "")),
                "arguments": str(getattr(tool_call.function, "arguments", "{}")),
            },
        }

    def _extract_text_content(self, content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = item.get("text")
                    if isinstance(text, str):
                        parts.append(text)
            return "\n".join(parts)
        return ""

    def _parse_tool_args(self, arguments: Any) -> dict[str, Any]:
        if isinstance(arguments, dict):
            return arguments
        if isinstance(arguments, str):
            text = arguments.strip()
            if not text:
                return {}
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                logger.warning("LiteAgent: failed to decode tool args: {}", self._compact_for_log(text))
        return {}

    def _extract_user_message_for_log(self, prompt: str) -> str:
        marker = "以下是本次用户输入："
        if marker in prompt:
            tail = prompt.rsplit(marker, maxsplit=1)[-1].strip()
            if tail:
                return tail
        memory_marker = "用户消息："
        if memory_marker in prompt:
            tail = prompt.rsplit(memory_marker, maxsplit=1)[-1].strip()
            if tail:
                return tail
        return prompt

    def _compact_for_log(self, text: str, limit: int = 200) -> str:
        normalized = " ".join(str(text).split())
        if len(normalized) <= limit:
            return normalized
        return f"{normalized[:limit]}...<truncated>"

    def _to_model_message(self, message: dict[str, Any]) -> dict[str, Any]:
        """转成 OpenAI 兼容消息，过滤本地持久化字段。"""
        role = str(message.get("role", ""))
        normalized: dict[str, Any] = {"role": role, "content": self._extract_text_content(message.get("content", ""))}
        if role == "assistant" and isinstance(message.get("tool_calls"), list):
            normalized["tool_calls"] = message["tool_calls"]
        if role == "tool":
            tool_call_id = message.get("tool_call_id")
            if tool_call_id:
                normalized["tool_call_id"] = str(tool_call_id)
        return normalized

    def _load_session_history(self, session_id: str) -> list[dict[str, Any]]:
        messages = self.session_manager.load_session(session_id) or []
        if not isinstance(messages, list):
            return []

        normalized: list[dict[str, Any]] = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role not in {"user", "assistant", "tool"}:
                continue
            item: dict[str, Any] = {"role": role}
            timestamp = msg.get("timestamp")
            if isinstance(timestamp, str) and timestamp.strip():
                item["timestamp"] = timestamp.strip()
            if role == "tool":
                tool_call_id = msg.get("tool_call_id")
                if not tool_call_id:
                    continue
                item["tool_call_id"] = str(tool_call_id)
            content = msg.get("content", "")
            item["content"] = self._extract_text_content(content)
            if role == "assistant" and isinstance(msg.get("tool_calls"), list):
                tool_calls: list[dict[str, Any]] = []
                for call in msg["tool_calls"]:
                    if not isinstance(call, dict):
                        continue
                    call_id = call.get("id")
                    func = call.get("function") if isinstance(call.get("function"), dict) else {}
                    name = func.get("name")
                    arguments = func.get("arguments", "{}")
                    if not call_id or not name:
                        continue
                    tool_calls.append(
                        {
                            "id": str(call_id),
                            "type": "function",
                            "function": {
                                "name": str(name),
                                "arguments": str(arguments),
                            },
                        }
                    )
                if tool_calls:
                    item["tool_calls"] = tool_calls
            normalized.append(item)

        return self._sanitize_history_for_tool_calling(self._trim_history(normalized))

    def _save_messages(self, session_id: str, all_messages: list[dict[str, Any]]) -> None:
        history = [msg for msg in all_messages if msg.get("role") in {"user", "assistant", "tool"}]
        self.session_manager.save_session(session_id, self._with_timestamps(self._trim_history(history)))

    def _with_timestamps(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        stamped: list[dict[str, Any]] = []
        for msg in history:
            item = dict(msg)
            timestamp = item.get("timestamp")
            if isinstance(timestamp, str) and timestamp.strip():
                item["timestamp"] = timestamp.strip()
            else:
                item["timestamp"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            stamped.append(item)
        return stamped

    def _trim_history(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        max_history = max(1, int(self.config.max_history_messages))
        if len(history) <= max_history:
            return history

        trimmed = history[-max_history:]
        # 截断后若以 tool 开头，直接丢弃前导 tool。
        while trimmed and trimmed[0].get("role") == "tool":
            trimmed = trimmed[1:]
        return trimmed

    def _normalize_conversation(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not messages:
            return []

        system_message: dict[str, Any] | None = None
        body = messages
        if messages[0].get("role") == "system":
            system_message = messages[0]
            body = messages[1:]

        normalized_body = self._sanitize_history_for_tool_calling(body)
        if system_message:
            return [system_message, *normalized_body]
        return normalized_body

    def _sanitize_history_for_tool_calling(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """修复消息序列，保证 function calling 轮次顺序合法。"""
        cleaned: list[dict[str, Any]] = []
        pending_ids: set[str] | None = None
        pending_start = -1
        received_ids: set[str] = set()
        idx = 0

        def _rollback_pending() -> None:
            nonlocal pending_ids, pending_start, received_ids
            if pending_ids is None:
                return
            del cleaned[pending_start:]
            pending_ids = None
            pending_start = -1
            received_ids = set()

        while idx < len(history):
            raw = history[idx]
            if not isinstance(raw, dict):
                idx += 1
                continue

            message = dict(raw)
            role = str(message.get("role", ""))

            # 截断后可能以 assistant/tool 开头，统一丢弃到首个 user。
            if not cleaned and role != "user":
                idx += 1
                continue

            if pending_ids is not None:
                if role == "tool":
                    tool_call_id = str(message.get("tool_call_id") or "")
                    if tool_call_id and tool_call_id in pending_ids and tool_call_id not in received_ids:
                        cleaned.append(message)
                        received_ids.add(tool_call_id)
                        if received_ids == pending_ids:
                            pending_ids = None
                            pending_start = -1
                            received_ids = set()
                    idx += 1
                    continue

                # assistant(tool_calls) 后如果没有完整的 tool 响应，回滚这个不完整轮次。
                _rollback_pending()
                continue

            if role == "tool":
                idx += 1
                continue

            if role == "assistant":
                tool_calls_raw = message.get("tool_calls")
                if isinstance(tool_calls_raw, list) and tool_calls_raw:
                    prev_role = str(cleaned[-1].get("role", "")) if cleaned else ""
                    if prev_role not in {"user", "tool"}:
                        idx += 1
                        continue

                    call_ids: list[str] = []
                    normalized_tool_calls: list[dict[str, Any]] = []
                    for call in tool_calls_raw:
                        if not isinstance(call, dict):
                            continue
                        call_id = str(call.get("id") or "")
                        func = call.get("function")
                        if not call_id or not isinstance(func, dict) or not func.get("name"):
                            continue
                        call_ids.append(call_id)
                        normalized_tool_calls.append(call)

                    if not call_ids:
                        message.pop("tool_calls", None)
                        cleaned.append(message)
                        idx += 1
                        continue

                    message["tool_calls"] = normalized_tool_calls
                    cleaned.append(message)
                    pending_ids = set(call_ids)
                    pending_start = len(cleaned) - 1
                    received_ids = set()
                    idx += 1
                    continue

            cleaned.append(message)
            idx += 1

        _rollback_pending()
        return cleaned
