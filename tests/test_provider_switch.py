from __future__ import annotations

import json
from pathlib import Path

from daimon.provider_switch import (
    ProviderProfile,
    ProviderSwitchConfig,
    apply_profile_to_settings,
    capture_current_profile,
    resolve_profile_env,
    switch_provider,
    update_dotenv_text,
    write_switch_config,
)


def test_resolve_profile_env_derives_matching_anthropic_keys() -> None:
    profile = ProviderProfile(
        name="mirror",
        settings_env={
            "ANTHROPIC_AUTH_TOKEN": "token-123",
            "ANTHROPIC_BASE_URL": "https://mirror.example.com",
        },
        dotenv_env={},
    )

    settings_updates, dotenv_updates = resolve_profile_env(profile)

    assert settings_updates["ANTHROPIC_AUTH_TOKEN"] == "token-123"
    assert dotenv_updates["ANTHROPIC_API_KEY"] == "token-123"
    assert dotenv_updates["ANTHROPIC_BASE_URL"] == "https://mirror.example.com"
    assert dotenv_updates["AGENT_PROVIDER"] == "claude"


def test_apply_profile_to_settings_preserves_previous_values_in_backup_keys() -> None:
    settings = {
        "language": "zh-CN",
        "env": {
            "ANTHROPIC_AUTH_TOKEN": "old-token",
            "ANTHROPIC_BASE_URL": "https://old.example.com",
        },
    }

    updated = apply_profile_to_settings(
        settings,
        {
            "ANTHROPIC_AUTH_TOKEN": "new-token",
            "ANTHROPIC_BASE_URL": "https://new.example.com",
        },
    )

    assert updated["env"]["ANTHROPIC_AUTH_TOKEN"] == "new-token"
    assert updated["env"]["ANTHROPIC_BASE_URL"] == "https://new.example.com"
    assert updated["env"]["_ANTHROPIC_AUTH_TOKEN"] == "old-token"
    assert updated["env"]["_ANTHROPIC_BASE_URL"] == "https://old.example.com"
    assert updated["language"] == "zh-CN"


def test_update_dotenv_text_replaces_existing_keys_and_appends_missing_ones() -> None:
    text = (
        "OPENAI_API_KEY=foo\n"
        "ANTHROPIC_API_KEY=old-token\n"
        "ANTHROPIC_BASE_URL=https://old.example.com\n"
    )

    updated = update_dotenv_text(
        text,
        {
            "ANTHROPIC_API_KEY": "new-token",
            "ANTHROPIC_BASE_URL": "https://new.example.com",
            "AGENT_PROVIDER": "claude",
        },
    )

    assert "ANTHROPIC_API_KEY=new-token" in updated
    assert "ANTHROPIC_BASE_URL=https://new.example.com" in updated
    assert "AGENT_PROVIDER=claude" in updated
    assert "OPENAI_API_KEY=foo" in updated


def test_capture_current_profile_reads_from_settings_and_dotenv(tmp_path: Path) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "env": {
                    "ANTHROPIC_AUTH_TOKEN": "token-1",
                    "ANTHROPIC_BASE_URL": "https://mirror.example.com",
                }
            }
        ),
        encoding="utf-8",
    )
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text("CLAUDE_CODE_ATTRIBUTION_HEADER=team-a\n", encoding="utf-8")

    profile = capture_current_profile(
        "current",
        settings_path=settings_path,
        dotenv_path=dotenv_path,
    )

    assert profile.settings_env["ANTHROPIC_AUTH_TOKEN"] == "token-1"
    assert profile.dotenv_env["ANTHROPIC_API_KEY"] == "token-1"
    assert profile.dotenv_env["ANTHROPIC_BASE_URL"] == "https://mirror.example.com"
    assert profile.dotenv_env["AGENT_PROVIDER"] == "claude"
    assert profile.dotenv_env["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "team-a"


def test_switch_provider_updates_settings_and_dotenv_and_marks_active(tmp_path: Path) -> None:
    config_path = tmp_path / "providers.json"
    write_switch_config(
        config_path,
        ProviderSwitchConfig(
            active=None,
            providers={
                "official": ProviderProfile(
                    name="official",
                    settings_env={
                        "ANTHROPIC_AUTH_TOKEN": "token-2",
                        "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
                    },
                    dotenv_env={},
                )
            },
        ),
    )

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": "token-1"}}),
        encoding="utf-8",
    )
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text("OPENAI_API_KEY=test\n", encoding="utf-8")

    result = switch_provider(
        config_path,
        "official",
        settings_path=settings_path,
        dotenv_path=dotenv_path,
    )

    assert result.settings_backup_path is not None
    assert result.dotenv_backup_path is not None

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["env"]["ANTHROPIC_AUTH_TOKEN"] == "token-2"
    assert settings["env"]["ANTHROPIC_BASE_URL"] == "https://api.anthropic.com"
    assert settings["env"]["_ANTHROPIC_AUTH_TOKEN"] == "token-1"

    dotenv_text = dotenv_path.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=test" in dotenv_text
    assert "ANTHROPIC_API_KEY=token-2" in dotenv_text
    assert "ANTHROPIC_BASE_URL=https://api.anthropic.com" in dotenv_text
    assert "AGENT_PROVIDER=claude" in dotenv_text

    saved_config = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved_config["active"] == "official"
