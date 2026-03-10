from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any


class SessionError(RuntimeError):
    """Session 相关错误。"""


class SessionCorruptedError(SessionError):
    """会话文件损坏或结构非法。"""

    def __init__(self, session_id: str, session_file: Path, reason: str) -> None:
        self.session_id = session_id
        self.session_file = session_file
        self.reason = reason
        super().__init__(f"session '{session_id}' corrupted at {session_file}: {reason}")


class SessionManager:
    """Session 管理器"""

    def __init__(self, session_dir: str) -> None:
        self._session_dir = Path(session_dir).expanduser()
        self._session_dir.mkdir(parents=True, exist_ok=True)
        self._path_cache: dict[str, Path] = {}
        self._snapshot_cache: dict[str, list[dict[str, Any]]] = {}

    def _default_session_file(self, session_id: str) -> Path:
        date_parts = datetime.now().strftime("%Y/%m/%d")
        return self._session_dir / date_parts / f"{session_id}.jsonl"

    def _resolve_session_file(self, session_id: str, *, create_if_missing: bool) -> Path | None:
        cached = self._path_cache.get(session_id)
        if cached and cached.exists():
            return cached
        if cached and not cached.exists():
            self._path_cache.pop(session_id, None)

        root_jsonl = self._session_dir / f"{session_id}.jsonl"
        if root_jsonl.exists():
            self._path_cache[session_id] = root_jsonl
            return root_jsonl

        root_json = self._session_dir / f"{session_id}.json"
        if root_json.exists():
            self._path_cache[session_id] = root_json
            return root_json

        matches = [
            path
            for path in [
                *self._session_dir.glob(f"**/{session_id}.jsonl"),
                *self._session_dir.glob(f"**/{session_id}.json"),
            ]
            if path.exists()
        ]
        if matches:
            resolved = max(matches, key=lambda item: (item.suffix == ".jsonl", item.stat().st_mtime))
            self._path_cache[session_id] = resolved
            return resolved

        if not create_if_missing:
            return None

        target = self._default_session_file(session_id)
        self._path_cache[session_id] = target
        return target

    def _serialize_json_line(self, message: dict[str, Any]) -> str:
        return json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"

    def _load_messages_from_file(self, session_file: Path) -> list[dict[str, Any]]:
        if not session_file.exists():
            return []

        if session_file.suffix == ".jsonl":
            messages: list[dict[str, Any]] = []
            with session_file.open("r", encoding="utf-8") as fp:
                for line_no, raw in enumerate(fp, start=1):
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise SessionCorruptedError(
                            session_file.stem,
                            session_file,
                            f"invalid JSONL at line {line_no}: {exc.msg}",
                        ) from exc
                    if isinstance(item, dict):
                        messages.append(item)
                        continue
                    raise SessionCorruptedError(
                        session_file.stem,
                        session_file,
                        f"invalid JSONL record at line {line_no}: expected object",
                    )
            return messages

        try:
            data = json.loads(session_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SessionCorruptedError(
                session_file.stem,
                session_file,
                f"invalid JSON: {exc.msg}",
            ) from exc
        if isinstance(data, dict):
            raw_messages = data.get("messages", [])
            if isinstance(raw_messages, list):
                return [item for item in raw_messages if isinstance(item, dict)]
            raise SessionCorruptedError(
                session_file.stem,
                session_file,
                "invalid JSON session payload: 'messages' must be a list",
            )
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        raise SessionCorruptedError(
            session_file.stem,
            session_file,
            "invalid session payload: expected object or list",
        )

    def _write_messages_atomically(self, session_file: Path, messages: list[dict[str, Any]]) -> None:
        fd, tmp_path = tempfile.mkstemp(prefix=f"{session_file.stem}.", suffix=".tmp", dir=session_file.parent)
        tmp_file = Path(tmp_path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                for message in messages:
                    fp.write(self._serialize_json_line(message))
                fp.flush()
                os.fsync(fp.fileno())

            os.replace(tmp_file, session_file)
        finally:
            tmp_file.unlink(missing_ok=True)

    def _append_messages(self, session_file: Path, new_messages: list[dict[str, Any]]) -> None:
        if not new_messages:
            return
        with session_file.open("a", encoding="utf-8") as fp:
            for message in new_messages:
                fp.write(self._serialize_json_line(message))
            fp.flush()
            os.fsync(fp.fileno())

    def save_session(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        """保存 session（JSONL，每条消息一行）"""
        resolved = self._resolve_session_file(session_id, create_if_missing=True)
        if resolved is None:
            return

        session_file = resolved if resolved.suffix == ".jsonl" else resolved.with_suffix(".jsonl")
        legacy_file = resolved if resolved.suffix == ".json" else None
        session_file.parent.mkdir(parents=True, exist_ok=True)

        previous = self._snapshot_cache.get(session_id)
        if previous is None:
            previous = self._load_messages_from_file(resolved)
            self._snapshot_cache[session_id] = deepcopy(previous)

        can_append = (
            session_file.exists()
            and previous is not None
            and len(messages) >= len(previous)
            and messages[: len(previous)] == previous
        )

        if can_append:
            self._append_messages(session_file, messages[len(previous) :])
        else:
            self._write_messages_atomically(session_file, messages)

        if legacy_file and legacy_file.exists():
            legacy_file.unlink(missing_ok=True)

        self._path_cache[session_id] = session_file
        self._snapshot_cache[session_id] = deepcopy(messages)

    def load_session(self, session_id: str) -> list[dict[str, Any]] | None:
        """加载 session"""
        session_file = self._resolve_session_file(session_id, create_if_missing=False)
        if session_file is None or not session_file.exists():
            return None

        try:
            messages = self._load_messages_from_file(session_file)
            self._snapshot_cache[session_id] = deepcopy(messages)
            return messages
        except SessionCorruptedError:
            raise
        except Exception as exc:
            raise SessionCorruptedError(session_id, session_file, str(exc)) from exc

    def delete_session(self, session_id: str) -> None:
        """删除 session"""
        self._path_cache.pop(session_id, None)
        self._snapshot_cache.pop(session_id, None)

        targets = set()
        direct_jsonl = self._session_dir / f"{session_id}.jsonl"
        direct_json = self._session_dir / f"{session_id}.json"
        if direct_jsonl.exists():
            targets.add(direct_jsonl)
        if direct_json.exists():
            targets.add(direct_json)
        targets.update(path for path in self._session_dir.glob(f"**/{session_id}.jsonl") if path.exists())
        targets.update(path for path in self._session_dir.glob(f"**/{session_id}.json") if path.exists())

        for path in targets:
            path.unlink(missing_ok=True)
