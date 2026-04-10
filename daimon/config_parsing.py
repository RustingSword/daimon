from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from daimon.config_env import _apply_env_overrides, _optional_str
from daimon.config_models import (
    AgentConfig,
    AppConfig,
    ConfigError,
    LiteAgentConfig,
    LoggingConfig,
    MemoryConfig,
    OpenAIAudioConfig,
    OpenAIConfig,
    OutputConfig,
    SchedulerJobConfig,
    StorageConfig,
    TelegramConfig,
    TriggersConfig,
    TTSConfig,
    WebhookConfig,
    WorkerConfig,
)


def _require(mapping: dict[str, Any], key: str) -> Any:
    if key not in mapping:
        raise ConfigError(f"Missing required config key: {key}")
    return mapping[key]


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser()
    data = yaml.safe_load(config_path.read_text())
    if not isinstance(data, dict):
        raise ConfigError("Config file root must be a mapping")

    telegram_raw = _require(data, "telegram")
    agent_raw = _require(data, "agent")
    openai_raw = data.get("openai", {}) or {}
    tts_raw = data.get("tts", {}) or {}
    storage_raw = _require(data, "storage")
    memory_raw = data.get("memory", {}) or {}
    logging_raw = data.get("logging", {})
    output_raw = data.get("output", {})
    workers_raw = data.get("workers", {}) or {}
    triggers_raw = data.get("triggers", {})

    app_config = AppConfig(
        telegram=TelegramConfig(
            token=_require(telegram_raw, "token"),
            media_dir=str(telegram_raw.get("media_dir") or "~/.daimon/telegram_media"),
            bundle_wait_seconds=float(telegram_raw.get("bundle_wait_seconds", 10.0)),
            startup_notify=bool(telegram_raw.get("startup_notify", False)),
            startup_chat_id=_optional_str(telegram_raw.get("startup_chat_id")),
            startup_message=str(telegram_raw.get("startup_message") or "Daimon 已就绪 ✅"),
            disable_notification=bool(telegram_raw.get("disable_notification", False)),
            disable_web_page_preview=bool(telegram_raw.get("disable_web_page_preview", False)),
            protect_content=bool(telegram_raw.get("protect_content", False)),
        ),
        agent=AgentConfig(
            workspace_dir=_require(agent_raw, "workspace_dir"),
            provider=str(agent_raw.get("provider", "codex")),
            codex_exec_path=str(agent_raw.get("codex_exec_path", "codex")),
            claude_model=str(agent_raw.get("claude_model", "claude-sonnet-4-5-20250929")),
            claude_fallback_model=str(agent_raw.get("claude_fallback_model", "claude-sonnet-4-5-20250929")),
            copilot_exec_path=str(agent_raw.get("copilot_exec_path", "copilot")),
            copilot_model=str(agent_raw.get("copilot_model", "claude-sonnet-4.6")),
            copilot_effort=str(agent_raw.get("copilot_effort", "high")),
            lite=_parse_lite_agent(agent_raw.get("lite", {}) or {}),
            timeout_seconds=int(agent_raw.get("timeout_seconds", 120)),
            max_retries=int(agent_raw.get("max_retries", 2)),
            retry_backoff_seconds=float(agent_raw.get("retry_backoff_seconds", 0.5)),
        ),
        openai=_parse_openai(openai_raw),
        tts=_parse_tts(tts_raw),
        storage=StorageConfig(
            db_path=_require(storage_raw, "db_path"),
            session_dir=_require(storage_raw, "session_dir"),
        ),
        memory=_parse_memory(memory_raw, agent_raw),
        logging=LoggingConfig(
            level=logging_raw.get("level", "INFO"),
            file=logging_raw.get("file"),
            max_bytes=int(logging_raw.get("max_bytes", 10 * 1024 * 1024)),
            backup_count=int(logging_raw.get("backup_count", 5)),
        ),
        output=OutputConfig(
            verbosity=str(output_raw.get("verbosity", "full")),
        ),
        workers=WorkerConfig(
            message_concurrency=int(workers_raw.get("message_concurrency", 1)),
            command_concurrency=int(workers_raw.get("command_concurrency", 1)),
            task_concurrency=int(workers_raw.get("task_concurrency", 1)),
        ),
        triggers=_parse_triggers(triggers_raw),
        config_path=str(config_path),
    )
    return _apply_env_overrides(app_config)


def _parse_openai(raw: Any) -> OpenAIConfig:
    if not isinstance(raw, dict):
        raw = {}
    audio_raw = raw.get("audio", {}) or {}
    if not isinstance(audio_raw, dict):
        audio_raw = {}
    audio_config = OpenAIAudioConfig(
        enabled=bool(audio_raw.get("enabled", True)),
        model=str(audio_raw.get("model", "whisper-1")),
        response_format=str(audio_raw.get("response_format", "json")),
        timeout_seconds=int(audio_raw.get("timeout_seconds", 30)),
        max_retries=int(audio_raw.get("max_retries", 2)),
        retry_backoff_seconds=float(audio_raw.get("retry_backoff_seconds", 0.5)),
    )
    base_url = raw.get("base_url", os.getenv("OPENAI_BASE_URL"))
    return OpenAIConfig(
        base_url=_optional_str(base_url),
        audio=audio_config,
    )


def _parse_tts(raw: Any) -> TTSConfig:
    if not isinstance(raw, dict):
        raw = {}
    return TTSConfig(
        enabled=bool(raw.get("enabled", True)),
        voice=str(raw.get("voice", "zh-CN-XiaoxiaoNeural")),
        rate=str(raw.get("rate", "+0%")),
        pitch=str(raw.get("pitch", "+0Hz")),
        timeout_seconds=int(raw.get("timeout_seconds", 30)),
        max_retries=int(raw.get("max_retries", 1)),
        retry_backoff_seconds=float(raw.get("retry_backoff_seconds", 0.5)),
        output_dir=_optional_str(raw.get("output_dir")),
    )


def _parse_triggers(raw: Any) -> TriggersConfig:
    if not isinstance(raw, dict):
        raw = {}
    scheduler_raw = raw.get("scheduler", []) or []
    webhook_raw = raw.get("webhook", {}) or {}

    scheduler = [
        SchedulerJobConfig(
            name=str(job.get("name", "")),
            cron=str(job.get("cron", "")),
            chat_id=_optional_str(job.get("chat_id")),
            message=_optional_str(job.get("message")),
            verbosity=_optional_str(job.get("verbosity")),
            provider=_optional_str(job.get("provider")),
        )
        for job in scheduler_raw
        if isinstance(job, dict)
    ]
    webhook = WebhookConfig(
        host=str(webhook_raw.get("host", "0.0.0.0")),
        port=int(webhook_raw.get("port", 8080)),
        token=_optional_str(webhook_raw.get("token")),
    )
    return TriggersConfig(scheduler=scheduler, webhook=webhook)


def _parse_memory(raw: Any, agent_raw: dict[str, Any]) -> MemoryConfig:
    if not isinstance(raw, dict):
        raw = {}
    workspace = raw.get("workspace_dir") or agent_raw.get("workspace_dir") or ""
    extra_raw = raw.get("extra_paths", []) or []
    extra_paths = [str(item) for item in extra_raw if isinstance(item, (str, bytes))]
    return MemoryConfig(
        enabled=bool(raw.get("enabled", True)),
        workspace_dir=str(workspace),
        db_path=str(raw.get("db_path", "~/.daimon/memory.sqlite")),
        max_results=int(raw.get("max_results", 6)),
        chunk_chars=int(raw.get("chunk_chars", 1600)),
        snippet_chars=int(raw.get("snippet_chars", 700)),
        extra_paths=extra_paths,
    )
def _parse_lite_agent(raw: Any) -> LiteAgentConfig:
    if not isinstance(raw, dict):
        raw = {}
    return LiteAgentConfig(
        openai_api_key=_optional_str(raw.get("openai_api_key")),
        openai_base_url=_optional_str(raw.get("openai_base_url")),
        model=str(raw.get("model", "gpt-4o-mini")),
        enable_codex_tool=bool(raw.get("enable_codex_tool", True)),
        enable_claude_code_tool=bool(raw.get("enable_claude_code_tool", False)),
        max_tokens=int(raw.get("max_tokens", 4096)),
        temperature=float(raw.get("temperature", 0.7)),
        timeout_seconds=int(raw.get("timeout_seconds", 30)),
        react_max_steps=max(1, int(raw.get("react_max_steps", 8))),
        max_history_messages=max(1, int(raw.get("max_history_messages", 40))),
        max_observation_chars=max(200, int(raw.get("max_observation_chars", 6000))),
    )
