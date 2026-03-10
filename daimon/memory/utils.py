from __future__ import annotations

import hashlib
import math
import os
import re
from array import array
from pathlib import Path
from typing import Sequence

from daimon.memory.types import ChunkHit, MemoryChunk

DEFAULT_EMBEDDING_MODEL = "text-embedding-3-large"
EMBEDDING_MODEL_ALIASES = {
    "text-embedding-large": DEFAULT_EMBEDDING_MODEL,
}
RRF_K = 60
MAX_QUERY_TERMS = 48
ASCII_TERM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{2,}")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


def chunk_text(content: str, max_chars: int) -> list[MemoryChunk]:
    lines = content.splitlines()
    if not lines:
        return []
    chunks: list[MemoryChunk] = []
    buf: list[str] = []
    start_line = 1
    size = 0
    limit = max(64, max_chars)

    def flush(end_line: int) -> None:
        nonlocal buf, size, start_line
        if not buf:
            return
        text = "\n".join(buf).strip()
        buf = []
        size = 0
        if not text:
            start_line = end_line + 1
            return
        chunks.append(
            MemoryChunk(
                start_line=start_line,
                end_line=end_line,
                text=text,
                hash=hash_text(text),
            )
        )
        start_line = end_line + 1

    for idx, line in enumerate(lines, start=1):
        if buf and line.lstrip().startswith("#"):
            flush(idx - 1)
        line_size = len(line) + 1
        if size + line_size > limit and buf:
            flush(idx - 1)
        buf.append(line)
        size += line_size
    flush(len(lines))
    return chunks


def build_bm25_query(query: str) -> str:
    normalized = re.sub(r"\s+", " ", query.strip().lower())
    if not normalized:
        return ""
    terms: list[str] = []
    terms.extend(ASCII_TERM_RE.findall(normalized))
    for seq in CJK_RE.findall(normalized):
        if len(seq) >= 3 and len(seq) <= 12:
            terms.append(seq)
        terms.extend(cjk_ngrams(seq))
    deduped = dedupe_terms(terms)[:MAX_QUERY_TERMS]
    if not deduped:
        escaped = normalized.replace('"', '""')
        return f'"{escaped}"'
    escaped_terms = [f'"{term.replace(chr(34), chr(34) * 2)}"' for term in deduped]
    return " OR ".join(escaped_terms)


def cjk_ngrams(text: str, min_n: int = 3, max_n: int = 4) -> list[str]:
    if len(text) < min_n:
        return []
    terms: list[str] = []
    upper = min(max_n, len(text))
    for size in range(upper, min_n - 1, -1):
        for idx in range(0, len(text) - size + 1):
            terms.append(text[idx : idx + size])
    return terms


def dedupe_terms(terms: Sequence[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for term in terms:
        cleaned = term.strip()
        if len(cleaned) < 3:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        deduped.append(cleaned)
    return deduped


def bm25_rank_to_score(rank: float) -> float:
    try:
        rank_value = abs(float(rank))
    except (TypeError, ValueError):
        return 0.0
    return 1.0 / (1.0 + rank_value)


def fuse_hits(hit_sets: Sequence[Sequence[ChunkHit]], limit: int) -> list[tuple[ChunkHit, float]]:
    fused: dict[str, tuple[ChunkHit, float]] = {}
    for hits in hit_sets:
        for rank, hit in enumerate(hits, start=1):
            increment = 1.0 / (RRF_K + rank)
            current = fused.get(hit.chunk_id)
            if current is None:
                fused[hit.chunk_id] = (hit, increment)
                continue
            fused[hit.chunk_id] = (current[0], current[1] + increment)

    ordered = sorted(fused.values(), key=lambda item: item[1], reverse=True)
    return ordered[:limit]


def resolve_embedding_model(model: str) -> str:
    cleaned = model.strip()
    if not cleaned:
        return DEFAULT_EMBEDDING_MODEL
    return EMBEDDING_MODEL_ALIASES.get(cleaned, cleaned)


def normalize_embedding(values: Sequence[float]) -> array:
    norm = math.sqrt(math.fsum(float(value) * float(value) for value in values))
    if norm <= 0.0:
        raise ValueError("embedding norm must be positive")
    return array("f", (float(value) / norm for value in values))


def dot_product(query: array, payload: bytes) -> float:
    target = array("f")
    target.frombytes(payload)
    if len(target) != len(query):
        return 0.0
    return float(math.fsum(left * right for left, right in zip(query, target, strict=False)))


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def truncate_text(text: str, max_chars: int) -> str:
    limit = max(20, max_chars)
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def relative_to_workspace(abs_path: Path, workspace_dir: Path) -> str:
    rel = safe_relative(abs_path, workspace_dir)
    if rel:
        return rel.replace(os.sep, "/")
    return str(abs_path)


def safe_relative(abs_path: Path, workspace_dir: Path) -> str | None:
    try:
        rel = abs_path.relative_to(workspace_dir)
    except ValueError:
        return None
    return str(rel)


def is_workspace_memory_path(rel_path: str) -> bool:
    normalized = rel_path.replace("\\", "/").lstrip("./")
    if not normalized:
        return False
    if normalized in {"MEMORY.md", "memory.md"}:
        return True
    return normalized.startswith("memory/")
