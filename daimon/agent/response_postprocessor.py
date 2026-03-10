from __future__ import annotations

from typing import Any, Iterable


def merge_media_items(*groups: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """合并多个 media 列表（去重）"""
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        if not group:
            continue
        for item in group:
            if not isinstance(item, dict):
                continue
            path = item.get("path") or item.get("file")
            key = str(path) if path else repr(sorted(item.items()))
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
    return merged


def merge_tts_texts(*texts: str | None) -> str | None:
    """合并多个 TTS 文本（去重）"""
    parts: list[str] = []
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        cleaned = text.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        parts.append(cleaned)
    if not parts:
        return None
    return "\n".join(parts)
