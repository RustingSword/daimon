from __future__ import annotations

from pathlib import Path
from typing import Iterable


def iter_memory_files(workspace_dir: Path, extra_paths: Iterable[str]) -> Iterable[Path]:
    seen: set[str] = set()

    def add_file(candidate: Path) -> None:
        try:
            if candidate.is_symlink() or not candidate.is_file():
                return
            if candidate.suffix.lower() != ".md":
                return
            key = str(candidate.resolve())
            if key in seen:
                return
            seen.add(key)
            yield_files.append(candidate)
        except OSError:
            return

    def walk_dir(root: Path) -> None:
        try:
            for entry in root.iterdir():
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    walk_dir(entry)
                elif entry.is_file() and entry.suffix.lower() == ".md":
                    add_file(entry)
        except OSError:
            return

    yield_files: list[Path] = []

    add_file(workspace_dir / "MEMORY.md")
    add_file(workspace_dir / "memory.md")
    memory_dir = workspace_dir / "memory"
    if memory_dir.exists() and memory_dir.is_dir() and not memory_dir.is_symlink():
        walk_dir(memory_dir)

    for raw in extra_paths:
        if not raw:
            continue
        extra = Path(raw).expanduser()
        if not extra.is_absolute():
            extra = (workspace_dir / extra).resolve()
        else:
            extra = extra.resolve()
        if not extra.exists() or extra.is_symlink():
            continue
        if extra.is_dir():
            walk_dir(extra)
        elif extra.is_file():
            add_file(extra)

    return yield_files
