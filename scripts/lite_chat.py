#!/usr/bin/env python3
"""LiteAgent 简易终端聊天界面（TUI/REPL）。

特性：
- 自动读取 `.env`
- 使用现有 `config.yaml` 初始化 LiteAgentProvider
- 支持多轮会话续接（session_id）
- 可显示工具调用进度
- 交互模式优先启用增强 TUI（历史建议、命令补全、底栏状态）
- 不可用时自动回退到 `readline` / 基础 `input()`
- 支持单次运行或交互式 REPL

用法：
  .venv/bin/python scripts/lite_chat.py --config config.yaml
  .venv/bin/python scripts/lite_chat.py --config config.yaml --session <session_id>
  .venv/bin/python scripts/lite_chat.py --config config.yaml --prompt "你好"
  .venv/bin/python scripts/lite_chat.py --config config.yaml --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from dotenv import find_dotenv, load_dotenv

from daimon.agent.lite_delivery import maybe_send_result_tts
from daimon.agent.lite_provider import LiteAgentProvider
from daimon.agent.provider import AgentResult
from daimon.config import load_config
from daimon.memory import MemoryManager

try:
    import readline
except ImportError:  # pragma: no cover - 依赖平台环境
    readline = None

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    from prompt_toolkit.completion import WordCompleter
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.styles import Style
except ImportError:  # pragma: no cover - 依赖平台环境
    PromptSession = None
    AutoSuggestFromHistory = None
    WordCompleter = None
    FileHistory = None
    KeyBindings = None
    Style = None


_HISTORY_FILE = Path.home() / ".daimon" / "lite_chat_history"
_PROMPT_HISTORY_FILE = Path.home() / ".daimon" / "lite_chat_prompt_history"
_HISTORY_LENGTH = 1000
_ANSI_RESET = "\033[0m"
_ANSI_BOLD = "\033[1m"
_ANSI_CYAN = "\033[36m"
_ANSI_DIM = "\033[2m"
_ANSI_REVERSE = "\033[7m"
_ANSI_YELLOW = "\033[33m"
_COMMANDS = [
    "/help",
    "/new",
    "/session",
    "/use",
    "/progress",
    "/retry",
    "/clear",
    "/exit",
    "/quit",
]

_PROMPT_STYLE = (
    Style.from_dict(
        {
            "prompt": "ansicyan bold",
            "toolbar": "bg:#334155 #e2e8f0",
            "toolbar.key": "bg:#334155 ansiyellow bold",
        }
    )
    if Style is not None
    else None
)


def _print(message: str = "") -> None:
    print(message, flush=True)


def _supports_ansi_output() -> bool:
    term = os.getenv("TERM", "").strip().lower()
    return sys.stdout.isatty() and term != "dumb" and os.getenv("NO_COLOR") is None


def _style_text(text: str, *codes: str, use_ansi: bool) -> str:
    if not text or not use_ansi or not codes:
        return text
    return f"{''.join(codes)}{text}{_ANSI_RESET}"


def _render_inline_markdown(text: str, *, use_ansi: bool) -> str:
    placeholders: dict[str, str] = {}

    def _stash(value: str) -> str:
        token = f"\x00md-{len(placeholders)}\x00"
        placeholders[token] = value
        return token

    text = re.sub(
        r"`([^`\n]+)`",
        lambda match: _stash(_style_text(match.group(1), _ANSI_REVERSE, use_ansi=use_ansi)),
        text,
    )
    text = re.sub(
        r"!\[([^\]]*)\]\(([^)]+)\)",
        lambda match: f"[image] {(match.group(1).strip() or match.group(2).strip())} ({match.group(2).strip()})",
        text,
    )

    def _render_link(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        url = match.group(2).strip()
        if not label or label == url:
            return url
        return f"{label} ({url})"

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _render_link, text)
    text = re.sub(
        r"(?<!\*)\*\*(.+?)\*\*(?!\*)",
        lambda match: _style_text(match.group(1), _ANSI_BOLD, use_ansi=use_ansi),
        text,
    )
    text = re.sub(
        r"(?<!_)__(.+?)__(?!_)",
        lambda match: _style_text(match.group(1), _ANSI_BOLD, use_ansi=use_ansi),
        text,
    )
    text = re.sub(
        r"~~(.+?)~~",
        lambda match: _style_text(match.group(1), _ANSI_DIM, use_ansi=use_ansi),
        text,
    )
    text = re.sub(
        r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)",
        lambda match: _style_text(match.group(1), _ANSI_DIM, use_ansi=use_ansi),
        text,
    )
    text = re.sub(
        r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)",
        lambda match: _style_text(match.group(1), _ANSI_DIM, use_ansi=use_ansi),
        text,
    )

    for token, value in placeholders.items():
        text = text.replace(token, value)
    return text


def _render_markdown_text(text: str, *, use_ansi: bool | None = None) -> str:
    if use_ansi is None:
        use_ansi = _supports_ansi_output()

    normalized = str(text or "").replace("\r\n", "\n")
    if not normalized:
        return ""

    rendered: list[str] = []
    in_code_block = False
    code_fence_char: str | None = None

    for raw_line in normalized.split("\n"):
        line = raw_line.rstrip()
        stripped = line.strip()

        fence_match = re.match(r"^([`~]{3,})(.*)$", stripped)
        if fence_match:
            fence_char = fence_match.group(1)[0]
            if not in_code_block:
                in_code_block = True
                code_fence_char = fence_char
                code_lang = fence_match.group(2).strip()
                if code_lang:
                    rendered.append(_style_text(f"[{code_lang}]", _ANSI_DIM, use_ansi=use_ansi))
            elif fence_char == code_fence_char:
                in_code_block = False
                code_fence_char = None
            continue

        if in_code_block:
            rendered.append(_style_text(f"  {raw_line}", _ANSI_YELLOW, use_ansi=use_ansi))
            continue

        if not stripped:
            rendered.append("")
            continue

        if re.fullmatch(r"(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,}", stripped):
            rendered.append(_style_text("─" * 60, _ANSI_DIM, use_ansi=use_ansi))
            continue

        heading_match = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading_match:
            heading_text = _render_inline_markdown(heading_match.group(2).strip(), use_ansi=use_ansi)
            rendered.append(_style_text(heading_text, _ANSI_BOLD, _ANSI_CYAN, use_ansi=use_ansi))
            continue

        quote_match = re.match(r"^(\s*)>\s?(.*)$", line)
        if quote_match:
            indent = quote_match.group(1)
            quote_text = _render_inline_markdown(quote_match.group(2), use_ansi=use_ansi)
            marker = _style_text("│", _ANSI_DIM, use_ansi=use_ansi)
            rendered.append(f"{indent}{marker} {quote_text}".rstrip())
            continue

        bullet_match = re.match(r"^(\s*)[-*+]\s+(.*)$", line)
        if bullet_match:
            indent = bullet_match.group(1)
            bullet_text = _render_inline_markdown(bullet_match.group(2), use_ansi=use_ansi)
            rendered.append(f"{indent}• {bullet_text}".rstrip())
            continue

        ordered_match = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
        if ordered_match:
            indent = ordered_match.group(1)
            index = ordered_match.group(2)
            item_text = _render_inline_markdown(ordered_match.group(3), use_ansi=use_ansi)
            rendered.append(f"{indent}{index}. {item_text}".rstrip())
            continue

        rendered.append(_render_inline_markdown(line, use_ansi=use_ansi))

    return "\n".join(rendered)


def _print_markdown(text: str) -> None:
    rendered = _render_markdown_text(text).rstrip()
    _print(rendered or "(空回复)")


def _truncate(text: str, limit: int = 200) -> str:
    normalized = " ".join(str(text).split())
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[:limit]}...<truncated>"


def _compact_payload(payload: Any, limit: int = 200) -> str:
    if payload is None:
        return "{}"
    try:
        rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        rendered = str(payload)
    return _truncate(rendered, limit=limit)


def _short_session(session_id: str | None) -> str:
    if not session_id:
        return "new"
    if len(session_id) <= 10:
        return session_id
    return session_id[:8]


def _print_banner(
    config_path: str,
    model: str,
    base_url: str | None,
    memory_enabled: bool,
    session_id: str | None,
    input_backend: str,
) -> None:
    _print("Lite Chat 已启动")
    _print(f"- config: {config_path}")
    _print(f"- model: {model}")
    _print(f"- base_url: {base_url or '<default>'}")
    _print(f"- memory: {'on' if memory_enabled else 'off'}")
    _print(f"- session: {session_id or '<new>'}")
    _print(f"- input: {input_backend}")
    _print("- 输入 `/help` 查看命令，`/exit` 退出")
    _print()


def _print_help() -> None:
    _print("可用命令：")
    _print("- /help              显示帮助")
    _print("- /new               开启新会话")
    _print("- /session           查看当前 session_id")
    _print("- /use <前缀>        按 session_id 前缀切换会话")
    _print("- /progress on|off   开关工具进度显示")
    _print("- /retry             重试上一条用户输入")
    _print("- /clear             清屏")
    _print("- /exit              退出")
    _print("- ↑/↓                浏览历史输入")
    _print("- Tab / Ctrl-Space   命令补全（增强 TUI 可用）")
    _print()


def _build_prompt_label(session_id: str | None) -> str:
    return f"lite[{_short_session(session_id)}]> "


def _build_bottom_toolbar(session_id: str | None, show_progress: bool) -> list[tuple[str, str]]:
    return [
        ("class:toolbar", " "),
        ("class:toolbar.key", "会话"),
        ("class:toolbar", f" {_short_session(session_id)} "),
        ("class:toolbar", "│ "),
        ("class:toolbar.key", "进度"),
        ("class:toolbar", f" {'on' if show_progress else 'off'} "),
        ("class:toolbar", "│ "),
        ("class:toolbar.key", "/help"),
        ("class:toolbar", " "),
        ("class:toolbar.key", "/retry"),
        ("class:toolbar", " "),
        ("class:toolbar.key", "/clear"),
        ("class:toolbar", " "),
        ("class:toolbar.key", "Ctrl-Space"),
        ("class:toolbar", " 补全 "),
    ]


def _collect_known_session_ids(provider: LiteAgentProvider, current_session_id: str | None) -> list[str]:
    seen: set[str] = set()
    collected: list[str] = []

    if current_session_id:
        seen.add(current_session_id)
        collected.append(current_session_id)

    lite_agent = getattr(provider, "_lite_agent", None)
    session_manager = getattr(lite_agent, "session_manager", None)
    session_dir = getattr(session_manager, "_session_dir", None)
    if not isinstance(session_dir, Path) or not session_dir.exists():
        return collected

    latest_mtime_by_session: dict[str, float] = {}
    for path in [*session_dir.glob("**/*.jsonl"), *session_dir.glob("**/*.json")]:
        if not path.is_file():
            continue
        session_id = path.stem.strip()
        if not session_id:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        existing = latest_mtime_by_session.get(session_id)
        if existing is None or mtime > existing:
            latest_mtime_by_session[session_id] = mtime

    for session_id, _mtime in sorted(
        latest_mtime_by_session.items(),
        key=lambda item: (item[1], item[0]),
        reverse=True,
    ):
        if session_id in seen:
            continue
        seen.add(session_id)
        collected.append(session_id)

    return collected


def _resolve_session_input(
    provider: LiteAgentProvider,
    target_session_id: str,
    current_session_id: str | None,
) -> tuple[str | None, str | None]:
    target = target_session_id.strip()
    if not target:
        return None, "用法：/use <session_id_prefix>"

    known_session_ids = _collect_known_session_ids(provider, current_session_id)
    lowered_target = target.lower()

    exact_matches = [session_id for session_id in known_session_ids if session_id.lower() == lowered_target]
    if exact_matches:
        return exact_matches[0], None

    prefix_matches = [session_id for session_id in known_session_ids if session_id.lower().startswith(lowered_target)]
    if len(prefix_matches) == 1:
        return prefix_matches[0], None

    if len(prefix_matches) > 1:
        preview = "、".join(prefix_matches[:5])
        if len(prefix_matches) > 5:
            preview = f"{preview} 等 {len(prefix_matches)} 个"
        return None, f"匹配到多个 session：{preview}；请提供更长前缀。"

    return None, f"未找到匹配的 session: {target}"


def _configure_line_editing() -> bool:
    if readline is None:
        return False

    try:
        _HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        if _HISTORY_FILE.exists():
            readline.read_history_file(str(_HISTORY_FILE))
        readline.set_history_length(_HISTORY_LENGTH)
        if hasattr(readline, "set_auto_history"):
            readline.set_auto_history(True)

        readline_doc = getattr(readline, "__doc__", "") or ""
        if "libedit" in readline_doc:
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")

        def _save_history() -> None:
            try:
                readline.write_history_file(str(_HISTORY_FILE))
            except OSError:
                return

        atexit.register(_save_history)
        return True
    except OSError:
        return False


def _build_prompt_session() -> Any | None:
    if (
        PromptSession is None
        or AutoSuggestFromHistory is None
        or WordCompleter is None
        or FileHistory is None
        or KeyBindings is None
    ):
        return None

    try:
        _PROMPT_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None

    bindings = KeyBindings()

    @bindings.add("c-space")
    def _start_completion(event: Any) -> None:
        event.current_buffer.start_completion(select_first=False)

    completer = WordCompleter(_COMMANDS, ignore_case=True, sentence=True)
    return PromptSession(
        history=FileHistory(str(_PROMPT_HISTORY_FILE)),
        auto_suggest=AutoSuggestFromHistory(),
        completer=completer,
        complete_while_typing=False,
        key_bindings=bindings,
        reserve_space_for_menu=6,
        style=_PROMPT_STYLE,
    )


def _clear_screen() -> None:
    print("\033[2J\033[H", end="", flush=True)


def _print_response(session_id: str | None, result: AgentResult) -> None:
    _print()
    _print(f"assistant[{_short_session(session_id)}]:")
    _print_markdown(result.response_text)
    if result.media:
        _print(f"\n[media] {len(result.media)} item(s)")
    if result.tts_text:
        _print(f"[tts] {_truncate(result.tts_text, limit=120)}")
    _print()


async def _deliver_tts_result(config: Any, result: AgentResult) -> None:
    delivery = await maybe_send_result_tts(config, result)
    if delivery is None:
        return
    if delivery.get("success"):
        message_id = delivery.get("message_id")
        if message_id is None:
            _print("[telegram] TTS 已发送")
            return
        _print(f"[telegram] TTS 已发送，message_id={message_id}")
        return
    error = delivery.get("error") or "未知错误"
    _print(f"[telegram] TTS 发送失败：{error}")


def _is_exit_command(text: str) -> bool:
    return text in {"/exit", "/quit"}


async def _read_user_input(
    prompt_session: Any | None,
    session_id: str | None,
    show_progress: bool,
) -> str:
    prompt_label = _build_prompt_label(session_id)
    if prompt_session is None:
        return await asyncio.to_thread(input, prompt_label)

    return await prompt_session.prompt_async(
        [("class:prompt", prompt_label)],
        bottom_toolbar=lambda: _build_bottom_toolbar(session_id, show_progress),
    )


async def _run_turn(
    provider: LiteAgentProvider,
    prompt: str,
    session_id: str | None,
    timeout_seconds: int,
    show_progress: bool,
) -> AgentResult:
    async def progress_callback(event: dict[str, Any]) -> None:
        if not show_progress:
            return
        event_type = str(event.get("type") or "")
        if event_type == "thread.started":
            return
        if event_type != "item.completed":
            return
        item = event.get("item") or {}
        item_type = str(item.get("type") or "")
        if item_type == "tool_use":
            name = str(item.get("name") or "<unknown>")
            payload = _compact_payload(item.get("input"))
            _print(f"[tool] {name} {payload}")
            return
        if item_type == "reasoning":
            reasoning = _truncate(str(item.get("text") or ""), limit=160)
            if reasoning:
                _print(f"[reasoning] {reasoning}")

    if timeout_seconds > 0:
        return await asyncio.wait_for(
            provider.run(prompt, session_id=session_id, progress_callback=progress_callback),
            timeout=timeout_seconds,
        )
    return await provider.run(prompt, session_id=session_id, progress_callback=progress_callback)


async def _interactive_loop(
    provider: LiteAgentProvider,
    config: Any,
    *,
    session_id: str | None,
    timeout_seconds: int,
    show_progress: bool,
    prompt_session: Any | None,
) -> int:
    current_session_id = session_id
    current_show_progress = show_progress
    last_user_prompt: str | None = None

    while True:
        try:
            raw = await _read_user_input(
                prompt_session,
                current_session_id,
                current_show_progress,
            )
        except EOFError:
            _print("\n收到 EOF，退出。")
            return 0
        except KeyboardInterrupt:
            _print("\n收到中断，退出。")
            return 0

        text = raw.strip()
        if not text:
            continue
        if _is_exit_command(text):
            _print("再见。")
            return 0
        if text == "/help":
            _print_help()
            continue
        if text == "/new":
            current_session_id = None
            _print("已切换为新会话。")
            continue
        if text == "/session":
            _print(f"当前 session_id: {current_session_id or '<new>'}")
            continue
        if text == "/retry":
            if not last_user_prompt:
                _print("暂无可重试的上一条输入。")
                continue
            text = last_user_prompt
            _print(f"[retry] {text}")
        elif text == "/clear":
            _clear_screen()
            continue
        elif text.startswith("/use "):
            target_session_id = text[5:].strip()
            resolved_session_id, resolve_error = _resolve_session_input(
                provider,
                target_session_id,
                current_session_id,
            )
            if resolve_error:
                _print(resolve_error)
                continue
            current_session_id = resolved_session_id
            _print(f"已切换到 session: {current_session_id}")
            continue
        elif text.startswith("/progress "):
            mode = text[10:].strip().lower()
            if mode not in {"on", "off"}:
                _print("用法：/progress on|off")
                continue
            current_show_progress = mode == "on"
            _print(f"工具进度显示已{'开启' if current_show_progress else '关闭'}。")
            continue

        last_user_prompt = text

        try:
            result = await _run_turn(
                provider,
                text,
                current_session_id,
                timeout_seconds=timeout_seconds,
                show_progress=current_show_progress,
            )
        except TimeoutError:
            _print("\n[error] 请求超时")
            _print()
            continue
        except KeyboardInterrupt:
            _print("\n[error] 用户中断当前请求")
            _print()
            continue
        except Exception as exc:  # noqa: BLE001
            _print(f"\n[error] {exc}")
            _print()
            continue

        current_session_id = result.session_id or current_session_id
        _print_response(current_session_id, result)
        await _deliver_tts_result(config, result)


async def _main() -> int:
    parser = argparse.ArgumentParser(description="LiteAgent 简易终端聊天界面")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--session", default=None, help="已有 session_id，用于续聊")
    parser.add_argument("--prompt", default=None, help="单次运行的 prompt；提供后执行一次即退出")
    parser.add_argument("--timeout", type=int, default=120, help="单次请求超时时间（秒）；0 表示不设超时")
    parser.add_argument("--dry-run", action="store_true", help="只验证初始化，不发起模型请求")
    parser.add_argument(
        "--show-progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否显示工具调用进度（默认开启）",
    )
    args = parser.parse_args()

    dotenv_path = find_dotenv() or ""
    load_dotenv(dotenv_path or None, override=False)

    config = load_config(args.config)
    memory = MemoryManager(config.memory)
    await memory.connect()

    try:
        provider = LiteAgentProvider(
            config.agent,
            memory=memory,
            telegram_token=config.telegram.token,
            default_chat_id=config.telegram.startup_chat_id,
            is_lite_chat=True,
            tts_config={
                "voice": config.tts.voice,
                "rate": config.tts.rate,
                "pitch": config.tts.pitch,
                "output_dir": config.tts.output_dir,
            },
        )
        if args.dry_run:
            _print("Lite Chat dry-run: provider 初始化成功")
            return 0

        if args.prompt is not None:
            result = await _run_turn(
                provider,
                args.prompt,
                args.session,
                timeout_seconds=args.timeout,
                show_progress=args.show_progress,
            )
            _print_markdown(result.response_text)
            await _deliver_tts_result(config, result)
            if result.session_id:
                _print(f"\nsession_id: {result.session_id}")
            return 0

        prompt_session = _build_prompt_session()
        if prompt_session is not None:
            input_backend = "prompt_toolkit"
        else:
            input_backend = "readline" if _configure_line_editing() else "basic"

        _print_banner(
            config_path=str(Path(args.config).expanduser()),
            model=config.agent.lite.model,
            base_url=config.agent.lite.openai_base_url,
            memory_enabled=bool(config.memory.enabled),
            session_id=args.session,
            input_backend=input_backend,
        )
        return await _interactive_loop(
            provider,
            config,
            session_id=args.session,
            timeout_seconds=args.timeout,
            show_progress=args.show_progress,
            prompt_session=prompt_session,
        )
    finally:
        await memory.close()


def main() -> None:
    raise SystemExit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
