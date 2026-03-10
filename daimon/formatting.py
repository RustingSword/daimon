from __future__ import annotations


def as_blockquote(text: str) -> str:
    lines = text.splitlines() or [text]
    return "\n".join(f"> {line}" if line else ">" for line in lines)


def format_code_block(label: str, content: str) -> str:
    return f"{label}\n```\n{content}\n```"


def format_tool_path(label: str, value: str) -> str:
    return f"{label}\n{value}"


def normalize_verbosity(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip().lower()
    aliases = {
        "full": "full",
        "verbose": "full",
        "debug": "full",
        "详细": "full",
        "detail": "full",
        "完整": "full",
        # normal: reasoning + agent_message + final (no tool details)
        "normal": "normal",
        "standard": "normal",
        "default": "normal",
        "reasoning": "normal",
        "thought": "normal",
        "trace": "normal",
        "思考": "normal",
        # compact: agent_message + final
        "compact": "compact",
        "minimal": "compact",
        "lite": "compact",
        "quiet": "compact",
        "status": "compact",
        "progress": "compact",
        "agent": "compact",
        "agent_message": "compact",
        "精简": "compact",
        "简洁": "compact",
        "简短": "compact",
        "安静": "compact",
        "状态": "compact",
        "进度": "compact",
        "提示": "compact",
        "result": "result",
        "final": "result",
        "output": "result",
        "results": "result",
        "only": "result",
        "结果": "result",
        "最终": "result",
        "仅结果": "result",
        "只结果": "result",
    }
    return aliases.get(raw)
