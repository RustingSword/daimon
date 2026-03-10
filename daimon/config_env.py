from __future__ import annotations

import os
from typing import Any

from daimon.config_models import AppConfig


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _apply_env_overrides(config: AppConfig) -> AppConfig:
    telegram_token = os.getenv("TELEGRAM_TOKEN")
    if telegram_token:
        config.telegram.token = telegram_token
    startup_notify = os.getenv("DAIMON_STARTUP_NOTIFY")
    if startup_notify is not None:
        config.telegram.startup_notify = startup_notify.lower() in {"1", "true", "yes", "on"}
    startup_chat_id = os.getenv("DAIMON_STARTUP_CHAT_ID")
    if startup_chat_id:
        config.telegram.startup_chat_id = startup_chat_id
    startup_message = os.getenv("DAIMON_STARTUP_MESSAGE")
    if startup_message:
        config.telegram.startup_message = startup_message

    agent_workspace = os.getenv("AGENT_WORKSPACE_DIR")
    if agent_workspace:
        config.agent.workspace_dir = agent_workspace
    agent_provider = os.getenv("AGENT_PROVIDER")
    if agent_provider:
        config.agent.provider = agent_provider
    codex_exec = os.getenv("CODEX_EXEC_PATH")
    if codex_exec:
        config.agent.codex_exec_path = codex_exec
    claude_model = os.getenv("CLAUDE_MODEL")
    if claude_model:
        config.agent.claude_model = claude_model
    claude_fallback_model = os.getenv("CLAUDE_FALLBACK_MODEL")
    if claude_fallback_model:
        config.agent.claude_fallback_model = claude_fallback_model
    openai_base_url = os.getenv("OPENAI_BASE_URL")
    if openai_base_url:
        config.openai.base_url = openai_base_url

    lite_api_key = os.getenv("LITE_AGENT_API_KEY")
    if lite_api_key:
        config.agent.lite.openai_api_key = lite_api_key
    lite_base_url = os.getenv("LITE_AGENT_BASE_URL")
    if lite_base_url:
        config.agent.lite.openai_base_url = lite_base_url

    db_path = os.getenv("DAIMON_DB_PATH")
    if db_path:
        config.storage.db_path = db_path
    session_dir = os.getenv("DAIMON_SESSION_DIR")
    if session_dir:
        config.storage.session_dir = session_dir
    memory_db = os.getenv("DAIMON_MEMORY_DB_PATH")
    if memory_db:
        config.memory.db_path = memory_db
    memory_workspace = os.getenv("DAIMON_MEMORY_WORKSPACE")
    if memory_workspace:
        config.memory.workspace_dir = memory_workspace

    webhook_token = os.getenv("WEBHOOK_TOKEN")
    if webhook_token:
        config.triggers.webhook.token = webhook_token
    webhook_host = os.getenv("WEBHOOK_HOST")
    if webhook_host:
        config.triggers.webhook.host = webhook_host
    webhook_port = os.getenv("WEBHOOK_PORT")
    if webhook_port:
        try:
            config.triggers.webhook.port = int(webhook_port)
        except ValueError:
            pass

    log_level = os.getenv("DAIMON_LOG_LEVEL")
    if log_level:
        config.logging.level = log_level
    log_file = os.getenv("DAIMON_LOG_FILE")
    if log_file:
        config.logging.file = log_file

    verbosity = os.getenv("DAIMON_VERBOSITY")
    if verbosity:
        config.output.verbosity = verbosity

    return config
