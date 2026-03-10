from __future__ import annotations

import os
from pathlib import Path

from loguru import logger


def load_dotenv_overrides(dotenv_path: Path) -> dict[str, str]:
    if not dotenv_path.exists():
        return {}
    try:
        from dotenv import dotenv_values

        values = dotenv_values(str(dotenv_path))
    except Exception:
        logger.debug("ClaudeAgent: failed to read dotenv file {}", str(dotenv_path))
        return {}

    overrides: dict[str, str] = {}
    for key, value in values.items():
        if not key or value is None:
            continue
        overrides[str(key)] = str(value)
    return overrides


def build_env_config(workspace_dir: str) -> dict[str, str]:
    env_config = dict(os.environ)
    dotenv_path = Path(workspace_dir).expanduser() / ".env"
    dotenv_overrides = load_dotenv_overrides(dotenv_path)
    if dotenv_overrides:
        env_config.update(dotenv_overrides)
    env_config["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env_config.pop("CLAUDECODE", None)
    return env_config
