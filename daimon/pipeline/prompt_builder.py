from __future__ import annotations

from pathlib import Path

from loguru import logger

from daimon.memory import MemoryManager


class PromptBuilder:
    def __init__(self, memory: MemoryManager, workspace_dir: str | Path | None = None) -> None:
        self._workspace_dir = (
            Path(workspace_dir).expanduser() if workspace_dir is not None else Path(memory.workspace_dir).expanduser()
        )
        self._agents_instructions = self._load_agents_instructions()

    async def build(
        self,
        text: str,
        attachments: list[dict],
        *,
        include_agents_instructions: bool = True,
    ) -> str:
        base_text = text or ""
        prompt = base_text
        if attachments:
            attachments_text = self._format_attachments_prompt(attachments)
            if prompt:
                prompt = f"{prompt}\n\n{attachments_text}"
            else:
                prompt = f"用户未提供文本，仅提供了附件。\n\n{attachments_text}"
        final_prompt = prompt or base_text
        if include_agents_instructions:
            return self._prepend_agents_instructions(final_prompt)
        return final_prompt

    @staticmethod
    def _format_attachments_prompt(attachments: list[dict]) -> str:
        lines = ["用户附件（请直接读取以下文件路径）："]
        for idx, item in enumerate(attachments, start=1):
            path = item.get("path") or item.get("file") or ""
            if not path:
                continue
            meta_parts = []
            item_type = item.get("type")
            if item_type:
                meta_parts.append(str(item_type))
            file_name = item.get("file_name")
            if file_name:
                meta_parts.append(str(file_name))
            mime_type = item.get("mime_type")
            if mime_type:
                meta_parts.append(str(mime_type))
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
            lines.append(f"{idx}. {path}{meta}")
        return "\n".join(lines)

    def _load_agents_instructions(self) -> str:
        candidates = [
            self._workspace_dir / "workspace" / "AGENTS.md",
            self._workspace_dir / "AGENTS.md",
        ]
        for path in candidates:
            if not path.is_file():
                continue
            try:
                content = path.read_text(encoding="utf-8").strip()
            except Exception:
                logger.exception("Failed to read AGENTS.md from {}", path)
                continue
            if content:
                logger.debug("PromptBuilder loaded AGENTS instructions from {}", path)
                return content
        logger.debug("PromptBuilder did not find AGENTS.md in expected paths: {}", candidates)
        return ""

    def _prepend_agents_instructions(self, prompt: str) -> str:
        if not prompt or not self._agents_instructions:
            return prompt
        return (
            "以下是启动时读取的 AGENTS.md 指令，请优先遵循：\n"
            f"{self._agents_instructions}\n\n"
            "以下是本次用户输入：\n"
            f"{prompt}"
        )
