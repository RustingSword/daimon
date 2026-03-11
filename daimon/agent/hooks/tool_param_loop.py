from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Any

from daimon.agent.runtime import HookAction, HookContext, NormalizedProviderEvent


@dataclass(frozen=True, slots=True)
class _ToolErrorSample:
    tool_name: str
    missing_parameters: tuple[str, ...]

    def summary(self) -> str:
        if self.missing_parameters:
            return f"{self.tool_name} 缺少 {', '.join(self.missing_parameters)}"
        return f"{self.tool_name} 参数缺失"


class ToolParamLoopHook:
    def __init__(self, threshold: int = 3, max_auto_recovery_attempts: int = 1) -> None:
        self._threshold = max(2, threshold)
        self._max_auto_recovery_attempts = max(0, max_auto_recovery_attempts)
        self._recent_errors: deque[_ToolErrorSample] = deque(maxlen=self._threshold)
        self._tool_uses: dict[str, tuple[str, dict[str, Any]]] = {}

    def on_event(self, event: NormalizedProviderEvent, context: HookContext) -> list[HookAction]:
        if event.type == "tool_call":
            tool_use_id = str(event.payload.get("tool_use_id") or "")
            tool_name = str(event.payload.get("name") or "工具")
            tool_input = event.payload.get("input")
            tool_input_dict = tool_input if isinstance(tool_input, dict) else {}
            self._tool_uses[tool_use_id] = (tool_name, tool_input_dict)
            return []

        if event.type != "tool_result":
            return []

        tool_use_id = str(event.payload.get("tool_use_id") or "")
        tool_name, _tool_input = self._tool_uses.pop(tool_use_id, ("工具", {}))
        text = str(event.payload.get("text") or "")
        is_error = bool(event.payload.get("is_error"))
        missing_parameters = self._extract_missing_parameters(text)
        if not is_error or not missing_parameters or "InputValidationError" not in text:
            self._recent_errors.clear()
            return []

        self._recent_errors.append(
            _ToolErrorSample(tool_name=tool_name, missing_parameters=missing_parameters)
        )
        if len(self._recent_errors) < self._threshold:
            return []

        summary = "；".join(sample.summary() for sample in self._recent_errors)
        if context.attempt >= self._max_auto_recovery_attempts or not context.session_id:
            return [
                HookAction.fail_run(
                    "Claude 检测到连续工具参数错误并已自动中断当前进程，"
                    "但自动恢复后仍未跳出循环。\n"
                    f"最近错误：{summary}"
                )
            ]

        return [
            HookAction.emit_progress(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "agent_message",
                        "text": "检测到 Claude 可能陷入工具参数死循环，已终止当前进程并恢复会话。",
                    },
                }
            ),
            HookAction.interrupt_current_run(),
            HookAction.resume_with_prompt(
                "死循环了，注意检查命令调用参数。\n"
                f"你刚才连续触发了工具参数校验错误：{summary}。\n"
                "请先检查最近失败工具的必填字段，不要再次发送空 input 或缺少必填参数的调用；"
                "然后从中断处继续完成当前任务。"
            ),
        ]

    def _extract_missing_parameters(self, text: str) -> tuple[str, ...]:
        names = re.findall(r"The required parameter `([^`]+)` is missing", text)
        unique_names: list[str] = []
        for name in names:
            if name not in unique_names:
                unique_names.append(name)
        return tuple(unique_names)
