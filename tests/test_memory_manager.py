from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from daimon.config import MemoryConfig
from daimon.memory import MemoryManager


class _FakeEmbeddingsEndpoint:
    def __init__(self, embed_fn):
        self._embed_fn = embed_fn

    async def create(self, *, model: str, input):
        del model
        inputs = [input] if isinstance(input, str) else list(input)
        data = [SimpleNamespace(index=index, embedding=self._embed_fn(text)) for index, text in enumerate(inputs)]
        return SimpleNamespace(data=data)


class _FakeEmbeddingClient:
    def __init__(self, embed_fn):
        self.embeddings = _FakeEmbeddingsEndpoint(embed_fn)


def _build_manager(tmp_path: Path, *, embedding_client=None) -> MemoryManager:
    config = MemoryConfig(
        enabled=True,
        workspace_dir=str(tmp_path),
        db_path=str(tmp_path / "memory.sqlite"),
        max_results=4,
        chunk_chars=400,
        snippet_chars=200,
        extra_paths=[],
    )
    return MemoryManager(config, embedding_client=embedding_client)


def _semantic_embedding(text: str) -> list[float]:
    lowered = text.lower()
    vector = [0.0, 0.0, 0.0, 0.0]
    if "可用性与风险" in text or "稳定性隐患" in text or "风险" in text:
        vector[0] = 1.0
    if "重启服务" in text or "restart" in lowered:
        vector[1] = 1.0
    if "架构级对比" in text or "架构级比较" in text:
        vector[2] = 1.0
    if vector == [0.0, 0.0, 0.0, 0.0]:
        vector[3] = 1.0
    return vector


@pytest.mark.asyncio
async def test_memory_search_bm25_handles_natural_language_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    (tmp_path / "memory").mkdir()
    (tmp_path / "MEMORY.md").write_text(
        "- 重启服务可直接运行 ./scripts/run.sh restart（无需延迟后台方式）\n",
        encoding="utf-8",
    )

    manager = _build_manager(tmp_path)
    await manager.connect()
    try:
        results = await manager.search("我之前关于重启服务是怎么约定的", max_results=2)
        assert results
        assert results[0].path == "MEMORY.md"
        assert "重启服务" in results[0].snippet
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_memory_search_uses_vector_candidates_when_bm25_misses(tmp_path: Path) -> None:
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "2026-03-07.md").write_text(
        "- 用户关注 AI Agent 基础设施（网关、鉴权、可用性与风险）\n",
        encoding="utf-8",
    )

    manager = _build_manager(
        tmp_path,
        embedding_client=_FakeEmbeddingClient(_semantic_embedding),
    )
    await manager.connect()
    try:
        results = await manager.search("稳定性隐患", max_results=2)
        assert results
        assert results[0].path == "memory/2026-03-07.md"
        assert "可用性与风险" in results[0].snippet
        status = await manager.status()
        assert status["embeddings"] > 0
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_memory_search_hybrid_prefers_dual_match(tmp_path: Path) -> None:
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "2026-03-07.md").write_text(
        "\n".join(
            [
                "- 重启服务可直接运行 ./scripts/run.sh restart。",
                "- 系统还支持普通命令执行。",
            ]
        ),
        encoding="utf-8",
    )

    manager = _build_manager(
        tmp_path,
        embedding_client=_FakeEmbeddingClient(_semantic_embedding),
    )
    await manager.connect()
    try:
        results = await manager.search("重启服务 restart", max_results=2)
        assert results
        assert results[0].path == "memory/2026-03-07.md"
        assert "restart" in results[0].snippet
    finally:
        await manager.close()
