"""Memory Tool - 混合记忆检索 / 读取 / 写入"""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from daimon.agent.tools.base import AgentTool, AgentToolResult
from daimon.memory import MemoryManager


class MemoryTool(AgentTool):
    """Memory 工具

    提供 LiteAgent 访问 Daimon 记忆库的能力：
    - search: 混合检索（BM25 + embedding）
    - read: 读取命中片段原文
    - add: 写入 daily/global memory
    - status: 查看索引状态
    - sync: 手动重建索引
    """

    def __init__(self, memory: MemoryManager) -> None:
        self._memory = memory

    @property
    def name(self) -> str:
        return "memory"

    @property
    def description(self) -> str:
        return (
            "检索和维护 Daimon 记忆库。适合回忆用户偏好、历史决策、既有约定、长期约束与待办。"
            "支持搜索、读取原文、写入记忆、查看索引状态和手动同步。"
        )

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "read", "add", "status", "sync"],
                    "description": "操作类型：search/read/add/status/sync",
                },
                "query": {"type": "string", "description": "搜索查询（action=search 时必填）"},
                "max_results": {
                    "type": "integer",
                    "description": "搜索返回条数（可选，默认走 memory 配置）",
                },
                "path": {"type": "string", "description": "记忆文件路径（action=read 时必填）"},
                "from_line": {"type": "integer", "description": "读取起始行（1-based，可选）"},
                "lines": {"type": "integer", "description": "读取行数（可选）"},
                "content": {"type": "string", "description": "要写入的记忆内容（action=add 时必填）"},
                "scope": {
                    "type": "string",
                    "enum": ["daily", "global"],
                    "description": "写入范围：daily 或 global（默认 daily）",
                },
                "title": {"type": "string", "description": "块写入标题（可选）"},
                "block": {
                    "type": "boolean",
                    "description": "daily 写入时是否按块追加（默认 false；传 title 时会自动按块）",
                },
                "force": {"type": "boolean", "description": "sync 时是否强制全量重建"},
            },
            "required": ["action"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        if not self._memory.enabled:
            return AgentToolResult(success=False, output="", error="Memory 功能未启用")

        action = str(kwargs.get("action") or "search").strip().lower()
        try:
            if action == "search":
                return await self._search(kwargs)
            if action == "read":
                return await self._read(kwargs)
            if action == "add":
                return await self._add(kwargs)
            if action == "status":
                return await self._status()
            if action == "sync":
                return await self._sync(kwargs)
            return AgentToolResult(success=False, output="", error=f"不支持的 action: {action}")
        except Exception as exc:  # noqa: BLE001 - 需要把错误转成 observation
            logger.exception("MemoryTool execution failed, action={}", action)
            return AgentToolResult(success=False, output="", error=str(exc))

    async def _search(self, kwargs: dict) -> AgentToolResult:
        query = str(kwargs.get("query") or "").strip()
        if not query:
            return AgentToolResult(success=False, output="", error="Missing required parameter: query")
        max_results = kwargs.get("max_results")
        limit = int(max_results) if max_results is not None else None
        results = await self._memory.search(query, max_results=limit)
        if not results:
            return AgentToolResult(success=True, output=f"未找到相关记忆：{query}")

        lines = [f"找到 {len(results)} 条相关记忆："]
        for index, item in enumerate(results, start=1):
            lines.append(
                f"{index}. {item.path}#L{item.start_line}-L{item.end_line} " f"(score={item.score:.4f})\n{item.snippet}"
            )
        lines.append("\n如需精确引用，请继续用 read 读取对应行。")
        return AgentToolResult(success=True, output="\n\n".join(lines))

    async def _read(self, kwargs: dict) -> AgentToolResult:
        path = str(kwargs.get("path") or "").strip()
        if not path:
            return AgentToolResult(success=False, output="", error="Missing required parameter: path")
        from_line = kwargs.get("from_line")
        line_count = kwargs.get("lines")
        start = int(from_line) if from_line is not None else None
        count = int(line_count) if line_count is not None else None
        content = await self._memory.read_snippet(path, from_line=start, lines=count)
        header = f"Path: {path}"
        if start or count:
            header += f"\nLines: {start or 1}-{(start or 1) + (count or 1) - 1}"
        return AgentToolResult(success=True, output=f"{header}\n{'-' * 40}\n{content}")

    async def _add(self, kwargs: dict) -> AgentToolResult:
        content = str(kwargs.get("content") or "").strip()
        if not content:
            return AgentToolResult(success=False, output="", error="Missing required parameter: content")

        scope = str(kwargs.get("scope") or "daily").strip().lower()
        title = str(kwargs.get("title") or "").strip() or None
        block_flag = kwargs.get("block")
        use_block = bool(block_flag) or title is not None

        target: Path | None
        if scope == "global":
            target = await self._memory.append_global_block(content, title=title)
        elif use_block:
            target = await self._memory.append_daily_block(content, title=title or "memory")
        else:
            target = await self._memory.append_daily(content)

        await self._memory.sync()
        path_text = str(target) if target is not None else "(unknown)"
        return AgentToolResult(success=True, output=f"已写入记忆：{path_text}")

    async def _status(self) -> AgentToolResult:
        stats = await self._memory.status()
        output = (
            f"memory status: files={stats.get('files', 0)}, "
            f"chunks={stats.get('chunks', 0)}, embeddings={stats.get('embeddings', 0)}"
        )
        return AgentToolResult(success=True, output=output)

    async def _sync(self, kwargs: dict) -> AgentToolResult:
        force = bool(kwargs.get("force", False))
        await self._memory.sync(force=force)
        stats = await self._memory.status()
        output = (
            f"memory sync 完成（force={str(force).lower()}）："
            f"files={stats.get('files', 0)}, chunks={stats.get('chunks', 0)}, embeddings={stats.get('embeddings', 0)}"
        )
        return AgentToolResult(success=True, output=output)
