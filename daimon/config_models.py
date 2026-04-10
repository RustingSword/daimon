from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class SchedulerJobConfig:
    name: str
    cron: str
    chat_id: str | None = None
    message: str | None = None
    verbosity: str | None = None
    provider: str | None = None


@dataclass(slots=True)
class WebhookConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    token: str | None = None


@dataclass(slots=True)
class TriggersConfig:
    scheduler: list[SchedulerJobConfig]
    webhook: WebhookConfig


@dataclass(slots=True)
class TelegramConfig:
    token: str
    media_dir: str = "~/.daimon/telegram_media"
    bundle_wait_seconds: float = 10.0
    startup_notify: bool = False
    startup_chat_id: str | None = None
    startup_message: str = "Daimon 已就绪 ✅"
    disable_notification: bool = False
    disable_web_page_preview: bool = False
    protect_content: bool = False


@dataclass(slots=True)
class LiteAgentConfig:
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    model: str = "gpt-4o-mini"
    enable_codex_tool: bool = True
    enable_claude_code_tool: bool = False
    max_tokens: int = 4096
    temperature: float = 0.7
    timeout_seconds: int = 30
    react_max_steps: int = 8
    max_history_messages: int = 40
    max_observation_chars: int = 6000


@dataclass(slots=True)
class AgentConfig:
    workspace_dir: str
    provider: str = "codex"
    codex_exec_path: str = "codex"
    claude_model: str = "claude-sonnet-4-5-20250929"
    claude_fallback_model: str = "claude-sonnet-4-5-20250929"
    copilot_exec_path: str = "copilot"
    copilot_model: str = "claude-sonnet-4.6"
    copilot_effort: str = "high"
    lite: LiteAgentConfig = field(default_factory=LiteAgentConfig)
    timeout_seconds: int = 120
    max_retries: int = 2
    retry_backoff_seconds: float = 0.5


@dataclass(slots=True)
class OpenAIAudioConfig:
    enabled: bool = True
    model: str = "whisper-1"
    response_format: str = "json"
    timeout_seconds: int = 30
    max_retries: int = 2
    retry_backoff_seconds: float = 0.5


@dataclass(slots=True)
class OpenAIConfig:
    base_url: str | None = None
    audio: OpenAIAudioConfig = field(default_factory=OpenAIAudioConfig)


@dataclass(slots=True)
class TTSConfig:
    enabled: bool = True
    voice: str = "zh-CN-XiaoxiaoNeural"
    rate: str = "+0%"
    pitch: str = "+0Hz"
    timeout_seconds: int = 30
    max_retries: int = 1
    retry_backoff_seconds: float = 0.5
    output_dir: str | None = None


@dataclass(slots=True)
class StorageConfig:
    db_path: str
    session_dir: str


@dataclass(slots=True)
class MemoryConfig:
    enabled: bool = True
    workspace_dir: str = ""
    db_path: str = "~/.daimon/memory.sqlite"
    max_results: int = 6
    chunk_chars: int = 1600
    snippet_chars: int = 700
    extra_paths: list[str] = field(default_factory=list)


@dataclass(slots=True)
class LoggingConfig:
    level: str = "INFO"
    file: str | None = None
    max_bytes: int = 10 * 1024 * 1024
    backup_count: int = 5


@dataclass(slots=True)
class OutputConfig:
    verbosity: str = "full"


@dataclass(slots=True)
class WorkerConfig:
    message_concurrency: int = 1
    command_concurrency: int = 1
    task_concurrency: int = 1


@dataclass(slots=True)
class AppConfig:
    telegram: TelegramConfig
    agent: AgentConfig
    openai: OpenAIConfig
    tts: TTSConfig
    storage: StorageConfig
    memory: MemoryConfig
    logging: LoggingConfig
    triggers: TriggersConfig
    output: OutputConfig
    workers: WorkerConfig
    config_path: str | None = None


class ConfigError(RuntimeError):
    pass
