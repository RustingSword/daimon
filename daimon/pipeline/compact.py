from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from loguru import logger

from daimon.agent.codex_provider import CodexError, CodexProcessError, CodexTimeoutError
from daimon.agent.session import SessionCorruptedError

_SUMMARY_PROMPT = "请总结到目前为止的对话内容，包含关键上下文、决策与待办事项，" "用简洁的要点列出，控制在 200 字以内。"


async def execute_compact(
    *,
    agent: Any,
    storage: Any,
    memory: Any,
    messenger: Any,
    chat_id: str,
    thread_id: str,
    session_id: object | None,
    provider: str,
    restore_on_failure: bool,
) -> None:
    normalized_session_id = _normalize_session_id(session_id)
    try:
        summary_result = await agent.run(
            _SUMMARY_PROMPT,
            session_id=str(thread_id),
            provider=provider,
        )
    except SessionCorruptedError:
        await messenger.send_markdown(
            str(chat_id),
            "会话压缩失败：检测到当前会话历史已损坏。建议使用 `/new` 创建新会话。",
            with_session_prefix=False,
        )
        if restore_on_failure:
            await _maybe_restore_session(storage, str(chat_id), str(thread_id), provider)
        return
    except CodexTimeoutError:
        await messenger.send_markdown(
            str(chat_id),
            "会话压缩超时，请稍后再试。",
            with_session_prefix=False,
        )
        if restore_on_failure:
            await _maybe_restore_session(storage, str(chat_id), str(thread_id), provider)
        return
    except CodexProcessError as exc:
        error_msg = str(exc)
        if "UTF-8" in error_msg:
            error_msg = f"会话文件可能已损坏。建议使用 `/new` 创建新会话。\n技术详情: {exc}"
        await messenger.send_markdown(
            str(chat_id),
            f"会话压缩失败: {error_msg}",
            with_session_prefix=False,
        )
        if restore_on_failure:
            await _maybe_restore_session(storage, str(chat_id), str(thread_id), provider)
        return

    summary = summary_result.response_text.strip()
    if not summary:
        await messenger.send_markdown(
            str(chat_id),
            "未获取到摘要内容，压缩失败。",
            with_session_prefix=False,
        )
        if restore_on_failure:
            await _maybe_restore_session(storage, str(chat_id), str(thread_id), provider)
        return

    try:
        title = "compact"
        if normalized_session_id is not None:
            title = f"compact session_id={normalized_session_id}"
        await memory.append_daily_block(summary, title=title)
        await memory.sync()
    except Exception:
        logger.exception("Failed to write compact summary to memory")

    await storage.save_summary(str(chat_id), summary)

    active_session = await storage.get_session(str(chat_id))
    skip_seed = bool(active_session and active_session.thread_id != str(thread_id))
    if not skip_seed:
        await storage.clear_session(str(chat_id))
        seed_prompt = "以下是之前对话的摘要，请基于这些内容继续后续对话：\n" + summary
        try:
            seed_result = await agent.run(seed_prompt, provider=provider)
        except CodexError:
            seed_result = None

        if seed_result and seed_result.thread_id:
            await storage.upsert_session(
                str(chat_id),
                seed_result.thread_id,
                provider,
            )

    if skip_seed:
        await messenger.send_markdown(
            str(chat_id),
            "会话已压缩。检测到新会话已开始，未自动重置。",
            with_session_prefix=False,
        )
    else:
        await messenger.send_markdown(
            str(chat_id),
            "会话已压缩并重置。",
            with_session_prefix=False,
        )

    try:
        await maybe_consolidate_yesterday_memory(agent=agent, memory=memory)
    except Exception:
        logger.exception("Failed to consolidate yesterday memory")


async def maybe_consolidate_yesterday_memory(*, agent: Any, memory: Any) -> None:
    if not memory.enabled:
        return
    workspace = memory.workspace_dir
    memory_dir = workspace / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    state_path = memory_dir / ".state.json"
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")) or {}
        except Exception:
            state = {}
    yesterday = (datetime.now() - timedelta(days=1)).date().isoformat()
    if state.get("last_consolidated") == yesterday:
        return
    yesterday_path = memory_dir / f"{yesterday}.md"
    if not yesterday_path.exists():
        return
    raw = yesterday_path.read_text(encoding="utf-8").strip()
    if not raw:
        state["last_consolidated"] = yesterday
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        return
    content = _truncate_text(raw, 4000)
    prompt = (
        "你是 Daimon 的记忆整理器。请从下面的“昨日记忆”中提炼适合长期记忆的要点，"
        "输出 3-8 条精炼的项目符号（每条不超过 30 字）。"
        "如果没有值得长期保留的内容，输出 NO_UPDATE。\n\n"
        f"昨日记忆（{yesterday}）:\n{content}\n"
    )
    result = await agent.run(prompt)
    response = (result.response_text or "").strip()
    if not response or response.upper().startswith("NO_UPDATE"):
        state["last_consolidated"] = yesterday
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        return
    await memory.append_global_block(response, title=f"{yesterday} consolidate")
    await memory.sync()
    state["last_consolidated"] = yesterday
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2))


async def _maybe_restore_session(storage: Any, chat_id: str, thread_id: str, provider: str) -> None:
    active_session = await storage.get_session(chat_id)
    if active_session:
        return
    await storage.upsert_session(
        chat_id,
        thread_id,
        provider,
        set_active=True,
    )


def _truncate_text(text: str, max_chars: int) -> str:
    limit = max(50, max_chars)
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(truncated)"


def _normalize_session_id(value: object | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
