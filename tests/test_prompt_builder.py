from __future__ import annotations

from pathlib import Path

import pytest

from daimon.pipeline.prompt_builder import PromptBuilder


class _FakeMemory:
    def __init__(
        self,
        workspace_dir: Path,
        enabled: bool = False,
    ) -> None:
        self.workspace_dir = workspace_dir
        self.enabled = enabled
        self.search_calls = 0

    async def search(self, text: str):
        del text
        self.search_calls += 1
        return []


@pytest.mark.asyncio
async def test_prompt_builder_loads_workspace_agents_md(tmp_path: Path) -> None:
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "AGENTS.md").write_text("workspace-rules", encoding="utf-8")
    memory = _FakeMemory(workspace_dir=tmp_path)
    builder = PromptBuilder(memory)  # type: ignore[arg-type]

    prompt = await builder.build("你好", [])

    assert "启动时读取的 AGENTS.md 指令" in prompt
    assert "workspace-rules" in prompt
    assert prompt.endswith("你好")


@pytest.mark.asyncio
async def test_prompt_builder_falls_back_to_root_agents_md(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("root-rules", encoding="utf-8")
    memory = _FakeMemory(workspace_dir=tmp_path)
    builder = PromptBuilder(memory)  # type: ignore[arg-type]

    prompt = await builder.build("请处理", [])

    assert "root-rules" in prompt
    assert prompt.endswith("请处理")


@pytest.mark.asyncio
async def test_prompt_builder_keeps_original_prompt_without_agents(tmp_path: Path) -> None:
    memory = _FakeMemory(workspace_dir=tmp_path)
    builder = PromptBuilder(memory)  # type: ignore[arg-type]

    prompt = await builder.build("原始输入", [])

    assert prompt == "原始输入"


@pytest.mark.asyncio
async def test_prompt_builder_can_skip_agents_instructions(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("root-rules", encoding="utf-8")
    memory = _FakeMemory(workspace_dir=tmp_path)
    builder = PromptBuilder(memory)  # type: ignore[arg-type]

    prompt = await builder.build("继续聊", [], include_agents_instructions=False)

    assert prompt == "继续聊"


@pytest.mark.asyncio
async def test_prompt_builder_does_not_query_memory_automatically(tmp_path: Path) -> None:
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "AGENTS.md").write_text("workspace-rules", encoding="utf-8")
    memory = _FakeMemory(workspace_dir=tmp_path, enabled=True)
    builder = PromptBuilder(memory)  # type: ignore[arg-type]

    prompt = await builder.build("给我总结", [])

    assert "workspace-rules" in prompt
    assert prompt.endswith("给我总结")
    assert memory.search_calls == 0
