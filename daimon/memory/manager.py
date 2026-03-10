from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import time
from array import array
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import aiosqlite
from openai import AsyncOpenAI

from daimon.config import MemoryConfig
from daimon.memory.files import iter_memory_files as _iter_memory_files
from daimon.memory.types import ChunkHit as _ChunkHit
from daimon.memory.types import MemoryChunk, MemoryFileEntry, MemorySearchResult
from daimon.memory.utils import DEFAULT_EMBEDDING_MODEL as _DEFAULT_EMBEDDING_MODEL
from daimon.memory.utils import (
    bm25_rank_to_score as _bm25_rank_to_score,
)
from daimon.memory.utils import build_bm25_query as _build_bm25_query
from daimon.memory.utils import chunk_text as _chunk_text
from daimon.memory.utils import dot_product as _dot_product
from daimon.memory.utils import fuse_hits as _fuse_hits
from daimon.memory.utils import hash_text as _hash_text
from daimon.memory.utils import is_workspace_memory_path as _is_workspace_memory_path
from daimon.memory.utils import normalize_embedding as _normalize_embedding
from daimon.memory.utils import relative_to_workspace as _relative_to_workspace
from daimon.memory.utils import resolve_embedding_model as _resolve_embedding_model
from daimon.memory.utils import safe_relative as _safe_relative
from daimon.memory.utils import truncate_text as _truncate_text

logger = logging.getLogger(__name__)

_VECTOR_RETRY_COOLDOWN_SECONDS = 300.0
_CANDIDATE_MULTIPLIER = 4


class MemoryManager:
    def __init__(
        self,
        config: MemoryConfig,
        *,
        embedding_client: AsyncOpenAI | None = None,
        embedding_model: str | None = None,
    ) -> None:
        self._config = config
        self._workspace_dir = Path(config.workspace_dir).expanduser()
        self._db_path = Path(config.db_path).expanduser()
        self._conn: aiosqlite.Connection | None = None
        self._sync_lock = asyncio.Lock()
        self._embedding_client = embedding_client
        self._embedding_model = _resolve_embedding_model(embedding_model or _DEFAULT_EMBEDDING_MODEL)
        self._vector_retry_after = 0.0
        self._vector_disabled_reason: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._config.enabled)

    @property
    def workspace_dir(self) -> Path:
        return self._workspace_dir

    async def connect(self) -> None:
        if not self.enabled:
            return
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self._workspace_dir.mkdir(parents=True, exist_ok=True)
            self._conn = await aiosqlite.connect(self._db_path)
            await self._conn.execute("PRAGMA journal_mode=WAL;")
            await self._conn.execute("PRAGMA foreign_keys=ON;")
            await self._ensure_schema()
        except Exception:
            logger.exception("Memory init failed; disabling memory feature")
            if self._conn:
                await self._conn.close()
            self._conn = None
            self._config.enabled = False

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    async def sync(self, force: bool = False) -> None:
        if not self.enabled:
            return
        async with self._sync_lock:
            conn = self._require_conn()
            files = await self._list_memory_files()
            active_paths = {entry.path for entry in files}

            for entry in files:
                if not force:
                    existing = await self._fetchone(
                        """
                        SELECT hash, COALESCE(embedding_ready, 0), COALESCE(embedding_model, '')
                        FROM files
                        WHERE path = ?
                        """,
                        (entry.path,),
                    )
                    if existing and existing[0] == entry.hash and self._file_index_is_current(existing):
                        continue
                await self._index_file(entry)

            stale_rows = await self._fetchall("SELECT path FROM files")
            for (path,) in stale_rows:
                if path in active_paths:
                    continue
                await conn.execute("DELETE FROM files WHERE path = ?", (path,))
                await conn.execute("DELETE FROM chunks WHERE path = ?", (path,))
                await conn.execute("DELETE FROM chunks_bm25 WHERE path = ?", (path,))
                await conn.execute("DELETE FROM chunk_embeddings WHERE path = ?", (path,))

            await conn.commit()

    async def search(self, query: str, max_results: int | None = None) -> list[MemorySearchResult]:
        if not self.enabled:
            return []
        cleaned = query.strip()
        if not cleaned:
            return []
        await self.sync()
        limit = max_results or self._config.max_results
        candidate_limit = max(limit * _CANDIDATE_MULTIPLIER, limit)

        bm25_hits = await self._search_bm25(cleaned, candidate_limit)
        vector_hits = await self._search_vector(cleaned, candidate_limit)
        fused_hits = _fuse_hits(
            [bm25_hits, vector_hits],
            limit=limit,
        )

        results: list[MemorySearchResult] = []
        for hit, score in fused_hits:
            results.append(
                MemorySearchResult(
                    path=hit.path,
                    start_line=hit.start_line,
                    end_line=hit.end_line,
                    score=score,
                    snippet=_truncate_text(hit.text, self._config.snippet_chars),
                )
            )
        return results

    async def read_snippet(self, path: str, from_line: int | None = None, lines: int | None = None) -> str:
        if not self.enabled:
            return ""
        abs_path = self._resolve_memory_path(path)
        content = abs_path.read_text(encoding="utf-8")
        if not from_line and not lines:
            return content
        start = max(1, from_line or 1)
        count = max(1, lines or 1)
        parts = content.splitlines()
        slice_lines = parts[start - 1 : start - 1 + count]
        return "\n".join(slice_lines)

    async def append_daily(self, text: str) -> Path | None:
        if not self.enabled:
            return None
        content = text.strip()
        if not content:
            return None
        target = self._daily_memory_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now().strftime("%H:%M")
        line = f"- [{now}] {content}"
        with target.open("a", encoding="utf-8") as handle:
            if target.stat().st_size > 0:
                handle.write("\n")
            handle.write(line)
        return target

    async def append_daily_block(self, text: str, title: str = "memory") -> Path | None:
        if not self.enabled:
            return None
        content = text.strip()
        if not content:
            return None
        target = self._daily_memory_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now().strftime("%H:%M")
        header = f"## {now} {title}".strip()
        block = f"{header}\n{content}".rstrip()
        with target.open("a", encoding="utf-8") as handle:
            if target.stat().st_size > 0:
                handle.write("\n\n")
            handle.write(block)
        return target

    async def append_global_block(self, text: str, title: str | None = None) -> Path | None:
        if not self.enabled:
            return None
        content = text.strip()
        if not content:
            return None
        target = self._workspace_dir / "MEMORY.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        header = f"## {title}".strip() if title else "## Consolidated"
        block = f"{header}\n{content}".rstrip()
        with target.open("a", encoding="utf-8") as handle:
            if target.stat().st_size > 0:
                handle.write("\n\n")
            handle.write(block)
        return target

    async def status(self) -> dict[str, int]:
        if not self.enabled:
            return {"files": 0, "chunks": 0, "embeddings": 0}
        row = await self._fetchone("SELECT COUNT(*) FROM files")
        files = int(row[0]) if row else 0
        row = await self._fetchone("SELECT COUNT(*) FROM chunks")
        chunks = int(row[0]) if row else 0
        row = await self._fetchone("SELECT COUNT(*) FROM chunk_embeddings")
        embeddings = int(row[0]) if row else 0
        return {"files": files, "chunks": chunks, "embeddings": embeddings}

    async def _ensure_schema(self) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY,
                hash TEXT NOT NULL,
                mtime INTEGER NOT NULL,
                size INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                embedding_ready INTEGER NOT NULL DEFAULT 0,
                embedding_model TEXT NOT NULL DEFAULT ''
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                hash TEXT NOT NULL,
                text TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path);")
        await conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_bm25 USING fts5(
                text,
                chunk_id UNINDEXED,
                path UNINDEXED,
                start_line UNINDEXED,
                end_line UNINDEXED,
                tokenize='trigram'
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunk_embeddings (
                chunk_id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                model TEXT NOT NULL,
                embedding BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_chunk_embeddings_model ON chunk_embeddings(model);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_chunk_embeddings_path ON chunk_embeddings(path);")
        await self._ensure_column("files", "embedding_ready", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("files", "embedding_model", "TEXT NOT NULL DEFAULT ''")
        await conn.commit()

    async def _ensure_column(self, table: str, column: str, definition: str) -> None:
        columns = await self._fetchall(f"PRAGMA table_info({table})")
        if any(str(row[1]) == column for row in columns):
            return
        await self._require_conn().execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    async def _index_file(self, entry: MemoryFileEntry) -> None:
        conn = self._require_conn()
        chunks = _chunk_text(entry.content, self._config.chunk_chars)
        now = int(datetime.now().timestamp())
        await conn.execute("DELETE FROM chunk_embeddings WHERE path = ?", (entry.path,))
        await conn.execute("DELETE FROM chunks WHERE path = ?", (entry.path,))
        await conn.execute("DELETE FROM chunks_bm25 WHERE path = ?", (entry.path,))

        chunk_rows: list[tuple[str, MemoryChunk]] = []
        for chunk in chunks:
            chunk_id = _hash_text(f"{entry.path}:{chunk.start_line}:{chunk.end_line}:{chunk.hash}")
            chunk_rows.append((chunk_id, chunk))
            await conn.execute(
                """
                INSERT INTO chunks (id, path, start_line, end_line, hash, text, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk_id,
                    entry.path,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.hash,
                    chunk.text,
                    now,
                ),
            )
            await conn.execute(
                """
                INSERT INTO chunks_bm25 (text, chunk_id, path, start_line, end_line)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chunk.text, chunk_id, entry.path, chunk.start_line, chunk.end_line),
            )

        embedding_ready = 1 if not chunk_rows else 0
        embedding_model = self._embedding_model if embedding_ready else ""
        embeddings = await self._embed_texts([chunk.text for _, chunk in chunk_rows])
        if embeddings and len(embeddings) == len(chunk_rows):
            for (chunk_id, _chunk), vector in zip(chunk_rows, embeddings, strict=False):
                await conn.execute(
                    """
                    INSERT INTO chunk_embeddings (chunk_id, path, model, embedding, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (chunk_id, entry.path, self._embedding_model, vector.tobytes(), now),
                )
            embedding_ready = 1
            embedding_model = self._embedding_model

        await conn.execute(
            """
            INSERT INTO files (
                path,
                hash,
                mtime,
                size,
                updated_at,
                embedding_ready,
                embedding_model
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                hash=excluded.hash,
                mtime=excluded.mtime,
                size=excluded.size,
                updated_at=excluded.updated_at,
                embedding_ready=excluded.embedding_ready,
                embedding_model=excluded.embedding_model
            """,
            (
                entry.path,
                entry.hash,
                entry.mtime,
                entry.size,
                now,
                embedding_ready,
                embedding_model,
            ),
        )

    async def _search_bm25(self, query: str, limit: int) -> list[_ChunkHit]:
        bm25_query = _build_bm25_query(query)
        if not bm25_query:
            return []
        try:
            rows = await self._fetchall(
                """
                SELECT chunk_id, path, start_line, end_line, text, bm25(chunks_bm25) AS rank
                FROM chunks_bm25
                WHERE chunks_bm25 MATCH ?
                ORDER BY rank ASC
                LIMIT ?
                """,
                (bm25_query, limit),
            )
        except sqlite3.OperationalError as exc:
            logger.warning("BM25 query failed; fallback to LIKE search: %s", exc)
            rows = await self._fetchall(
                """
                SELECT id, path, start_line, end_line, text, 0.0 AS rank
                FROM chunks
                WHERE text LIKE ?
                LIMIT ?
                """,
                (f"%{query}%", limit),
            )

        results: list[_ChunkHit] = []
        for chunk_id, path, start_line, end_line, text, rank in rows:
            results.append(
                _ChunkHit(
                    chunk_id=str(chunk_id),
                    path=str(path),
                    start_line=int(start_line),
                    end_line=int(end_line),
                    text=str(text),
                    score=_bm25_rank_to_score(rank),
                )
            )
        return results

    async def _search_vector(self, query: str, limit: int) -> list[_ChunkHit]:
        if not self._can_attempt_vector_search():
            return []
        vectors = await self._embed_texts([query])
        if not vectors:
            return []
        query_vector = vectors[0]
        rows = await self._fetchall(
            """
            SELECT e.chunk_id, c.path, c.start_line, c.end_line, c.text, e.embedding
            FROM chunk_embeddings e
            JOIN chunks c ON c.id = e.chunk_id
            WHERE e.model = ?
            """,
            (self._embedding_model,),
        )
        scored: list[_ChunkHit] = []
        for chunk_id, path, start_line, end_line, text, payload in rows:
            similarity = _dot_product(query_vector, payload)
            if similarity <= 0.0:
                continue
            scored.append(
                _ChunkHit(
                    chunk_id=str(chunk_id),
                    path=str(path),
                    start_line=int(start_line),
                    end_line=int(end_line),
                    text=str(text),
                    score=similarity,
                )
            )
        if not scored:
            return []

        scored.sort(key=lambda item: item.score, reverse=True)
        if len(scored) == 1:
            return scored[:limit]

        scores = [item.score for item in scored]
        mean_score = sum(scores) / len(scores)
        variance = sum((score - mean_score) ** 2 for score in scores) / len(scores)
        stddev = variance**0.5
        threshold = mean_score + max(0.02, stddev * 0.5)
        filtered = [item for item in scored if item.score >= threshold]
        if not filtered and scored[0].score > mean_score:
            filtered = scored[:1]
        return filtered[:limit]

    async def _embed_texts(self, texts: Sequence[str]) -> list[array] | None:
        inputs = [text.strip() for text in texts if text and text.strip()]
        if not inputs or not self._can_attempt_vector_search():
            return None
        client = self._ensure_embedding_client()
        if not client:
            return None
        try:
            response = await client.embeddings.create(
                model=self._embedding_model,
                input=inputs,
            )
        except Exception:
            self._vector_retry_after = time.monotonic() + _VECTOR_RETRY_COOLDOWN_SECONDS
            logger.exception("Memory embeddings request failed")
            return None

        records = sorted(response.data, key=lambda item: int(getattr(item, "index", 0)))
        if len(records) != len(inputs):
            logger.warning(
                "Memory embeddings count mismatch: expected=%s actual=%s",
                len(inputs),
                len(records),
            )
            return None

        vectors: list[array] = []
        for item in records:
            raw_embedding = getattr(item, "embedding", None)
            if not raw_embedding:
                logger.warning("Memory embeddings response missing embedding payload")
                return None
            try:
                vectors.append(_normalize_embedding(raw_embedding))
            except ValueError:
                logger.warning("Memory embeddings response produced zero-norm vector")
                return None

        self._vector_retry_after = 0.0
        return vectors

    def _ensure_embedding_client(self) -> AsyncOpenAI | None:
        if self._vector_disabled_reason is not None:
            return None
        if self._embedding_client is not None:
            return self._embedding_client

        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            self._vector_disabled_reason = "OPENAI_API_KEY missing"
            logger.info("Memory vector search disabled: OPENAI_API_KEY missing")
            return None

        self._embedding_client = AsyncOpenAI(
            api_key=api_key,
            base_url=os.getenv("OPENAI_BASE_URL"),
        )
        return self._embedding_client

    def _can_attempt_vector_search(self) -> bool:
        if self._vector_disabled_reason is not None:
            return False
        return time.monotonic() >= self._vector_retry_after

    def _file_index_is_current(self, row: Sequence[Any]) -> bool:
        if not self._can_attempt_vector_search():
            return True
        embedding_ready = bool(row[1]) if len(row) > 1 else False
        embedding_model = str(row[2]) if len(row) > 2 else ""
        return embedding_ready and embedding_model == self._embedding_model

    async def _list_memory_files(self) -> list[MemoryFileEntry]:
        files = list(_iter_memory_files(self._workspace_dir, self._config.extra_paths))
        entries: list[MemoryFileEntry] = []
        for abs_path in files:
            try:
                stat = abs_path.stat()
                content = abs_path.read_text(encoding="utf-8")
            except OSError:
                continue
            path = _relative_to_workspace(abs_path, self._workspace_dir)
            entries.append(
                MemoryFileEntry(
                    path=path,
                    abs_path=abs_path,
                    mtime=int(stat.st_mtime),
                    size=int(stat.st_size),
                    hash=_hash_text(content),
                    content=content,
                )
            )
        return entries

    def _resolve_memory_path(self, value: str) -> Path:
        raw = value.strip()
        if not raw:
            raise ValueError("path required")
        abs_path = Path(raw).expanduser()
        if not abs_path.is_absolute():
            abs_path = (self._workspace_dir / abs_path).resolve()
        else:
            abs_path = abs_path.resolve()

        if not abs_path.name.endswith(".md"):
            raise ValueError("path required")
        if abs_path.is_symlink() or not abs_path.is_file():
            raise ValueError("path required")

        rel_path = _safe_relative(abs_path, self._workspace_dir)
        if rel_path and _is_workspace_memory_path(rel_path):
            return abs_path

        if self._is_allowed_extra_path(abs_path):
            return abs_path

        raise ValueError("path required")

    def _is_allowed_extra_path(self, abs_path: Path) -> bool:
        for raw in self._config.extra_paths:
            if not raw:
                continue
            extra = Path(raw).expanduser()
            if not extra.is_absolute():
                extra = (self._workspace_dir / extra).resolve()
            else:
                extra = extra.resolve()
            if not extra.exists() or extra.is_symlink():
                continue
            if extra.is_dir():
                try:
                    abs_path.relative_to(extra)
                    return True
                except ValueError:
                    continue
            if extra.is_file() and extra.name.endswith(".md") and abs_path == extra:
                return True
        return False

    def _daily_memory_path(self) -> Path:
        day = datetime.now().strftime("%Y-%m-%d")
        return self._workspace_dir / "memory" / f"{day}.md"

    def _require_conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise RuntimeError("Memory database not connected")
        return self._conn

    async def _fetchone(self, query: str, params: tuple | None = None):
        conn = self._require_conn()
        async with conn.execute(query, params or ()) as cursor:
            return await cursor.fetchone()

    async def _fetchall(self, query: str, params: tuple | None = None):
        conn = self._require_conn()
        async with conn.execute(query, params or ()) as cursor:
            return await cursor.fetchall()
