from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class MemorySearchResult:
    path: str
    start_line: int
    end_line: int
    score: float
    snippet: str


@dataclass(slots=True)
class MemoryFileEntry:
    path: str
    abs_path: Path
    mtime: int
    size: int
    hash: str
    content: str


@dataclass(slots=True)
class MemoryChunk:
    start_line: int
    end_line: int
    text: str
    hash: str


@dataclass(slots=True)
class ChunkHit:
    chunk_id: str
    path: str
    start_line: int
    end_line: int
    text: str
    score: float
