from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from dotenv import dotenv_values

DEFAULT_SETTINGS_PATH = Path.home() / ".claude" / "settings.json"
DEFAULT_PROFILE_PATH = Path.home() / ".claude" / "provider-switch.json"
BACKUP_KEY_MAP = {
    "ANTHROPIC_AUTH_TOKEN": "_ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL": "_ANTHROPIC_BASE_URL",
}
SAFE_DOTENV_VALUE = re.compile(r"^[A-Za-z0-9_./:@+-]+$")
DOTENV_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=")
PROFILE_HELP = (
    "provider 配置文件，默认使用 ~/.claude/provider-switch.json。"
    "可先运行 init 从当前配置生成模板。"
)


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    description: str | None = None
    settings_env: dict[str, str] = field(default_factory=dict)
    dotenv_env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderSwitchConfig:
    active: str | None
    providers: dict[str, ProviderProfile]


@dataclass(frozen=True)
class SwitchResult:
    provider: str
    settings_path: Path
    dotenv_path: Path
    settings_backup_path: Path | None
    dotenv_backup_path: Path | None
    settings_updates: dict[str, str]
    dotenv_updates: dict[str, str]


@dataclass(frozen=True)
class CurrentSnapshot:
    active_profile: str | None
    settings_env: dict[str, str]
    dotenv_env: dict[str, str]


def _normalize_string_map(raw: Any, *, field_name: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{field_name} 必须是对象")

    normalized: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ValueError(f"{field_name} 的 key 必须是字符串")
        if value is None:
            continue
        normalized[key] = str(value)
    return normalized


def _profile_from_raw(name: str, raw: Any) -> ProviderProfile:
    if not isinstance(raw, dict):
        raise ValueError(f"provider {name} 必须是对象")
    return ProviderProfile(
        name=name,
        description=str(raw["description"]) if raw.get("description") is not None else None,
        settings_env=_normalize_string_map(raw.get("settings_env"), field_name=f"{name}.settings_env"),
        dotenv_env=_normalize_string_map(raw.get("dotenv_env"), field_name=f"{name}.dotenv_env"),
    )


def load_switch_config(path: Path) -> ProviderSwitchConfig:
    if not path.exists():
        raise FileNotFoundError(f"未找到 provider 配置文件: {path}")

    raw = json.loads(path.read_text(encoding="utf-8"))
    providers_raw = raw.get("providers")
    if not isinstance(providers_raw, dict) or not providers_raw:
        raise ValueError("providers 必须存在且不能为空")

    providers = {name: _profile_from_raw(name, value) for name, value in providers_raw.items()}
    active = raw.get("active")
    if active is not None and not isinstance(active, str):
        raise ValueError("active 必须是字符串")
    return ProviderSwitchConfig(active=active, providers=providers)


def write_switch_config(path: Path, config: ProviderSwitchConfig) -> None:
    data = {
        "active": config.active,
        "providers": {
            name: {
                "description": profile.description,
                "settings_env": profile.settings_env,
                "dotenv_env": profile.dotenv_env,
            }
            for name, profile in config.providers.items()
        },
    }
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_settings(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"env": {}}

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"settings.json 不是合法对象: {path}")
    env = data.get("env")
    if env is None:
        data["env"] = {}
    elif not isinstance(env, dict):
        raise ValueError(f"settings.json 的 env 字段必须是对象: {path}")
    return data


def capture_current_profile(
    name: str,
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    dotenv_path: Path,
) -> ProviderProfile:
    settings = read_settings(settings_path)
    settings_env = {
        key: str(value)
        for key, value in settings.get("env", {}).items()
        if key
        in {
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_ATTRIBUTION_HEADER",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
        }
        and value is not None
    }

    dotenv_values_map = _read_dotenv_map(dotenv_path)
    dotenv_env: dict[str, str] = {}
    for key in (
        "AGENT_PROVIDER",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_ATTRIBUTION_HEADER",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    ):
        value = dotenv_values_map.get(key)
        if value is not None:
            dotenv_env[key] = value

    if "ANTHROPIC_API_KEY" not in dotenv_env and "ANTHROPIC_AUTH_TOKEN" in settings_env:
        dotenv_env["ANTHROPIC_API_KEY"] = settings_env["ANTHROPIC_AUTH_TOKEN"]
    if "ANTHROPIC_BASE_URL" not in dotenv_env and "ANTHROPIC_BASE_URL" in settings_env:
        dotenv_env["ANTHROPIC_BASE_URL"] = settings_env["ANTHROPIC_BASE_URL"]
    if "CLAUDE_CODE_ATTRIBUTION_HEADER" not in dotenv_env and "CLAUDE_CODE_ATTRIBUTION_HEADER" in settings_env:
        dotenv_env["CLAUDE_CODE_ATTRIBUTION_HEADER"] = settings_env["CLAUDE_CODE_ATTRIBUTION_HEADER"]
    dotenv_env.setdefault("AGENT_PROVIDER", "claude")

    return ProviderProfile(
        name=name,
        description="从当前 ~/.claude/settings.json 和项目 .env 自动生成",
        settings_env=settings_env,
        dotenv_env=dotenv_env,
    )


def build_example_profile(name: str = "example") -> ProviderProfile:
    return ProviderProfile(
        name=name,
        description="复制并替换为你的另一个 provider",
        settings_env={
            "ANTHROPIC_AUTH_TOKEN": "replace-me",
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
        },
        dotenv_env={
            "AGENT_PROVIDER": "claude",
            "ANTHROPIC_API_KEY": "replace-me",
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
        },
    )


def resolve_profile_env(profile: ProviderProfile) -> tuple[dict[str, str], dict[str, str]]:
    settings_updates = dict(profile.settings_env)
    dotenv_updates = dict(profile.dotenv_env)

    if "ANTHROPIC_AUTH_TOKEN" not in settings_updates and "ANTHROPIC_API_KEY" in dotenv_updates:
        settings_updates["ANTHROPIC_AUTH_TOKEN"] = dotenv_updates["ANTHROPIC_API_KEY"]
    if "ANTHROPIC_API_KEY" not in dotenv_updates and "ANTHROPIC_AUTH_TOKEN" in settings_updates:
        dotenv_updates["ANTHROPIC_API_KEY"] = settings_updates["ANTHROPIC_AUTH_TOKEN"]

    if "ANTHROPIC_BASE_URL" not in settings_updates and "ANTHROPIC_BASE_URL" in dotenv_updates:
        settings_updates["ANTHROPIC_BASE_URL"] = dotenv_updates["ANTHROPIC_BASE_URL"]
    if "ANTHROPIC_BASE_URL" not in dotenv_updates and "ANTHROPIC_BASE_URL" in settings_updates:
        dotenv_updates["ANTHROPIC_BASE_URL"] = settings_updates["ANTHROPIC_BASE_URL"]

    if "CLAUDE_CODE_ATTRIBUTION_HEADER" not in settings_updates and "CLAUDE_CODE_ATTRIBUTION_HEADER" in dotenv_updates:
        settings_updates["CLAUDE_CODE_ATTRIBUTION_HEADER"] = dotenv_updates["CLAUDE_CODE_ATTRIBUTION_HEADER"]
    if "CLAUDE_CODE_ATTRIBUTION_HEADER" not in dotenv_updates and "CLAUDE_CODE_ATTRIBUTION_HEADER" in settings_updates:
        dotenv_updates["CLAUDE_CODE_ATTRIBUTION_HEADER"] = settings_updates["CLAUDE_CODE_ATTRIBUTION_HEADER"]

    if "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" not in settings_updates and "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in dotenv_updates:
        settings_updates["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = dotenv_updates["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"]
    if "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" not in dotenv_updates and "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in settings_updates:
        dotenv_updates["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = settings_updates["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"]

    if settings_updates or dotenv_updates:
        dotenv_updates.setdefault("AGENT_PROVIDER", "claude")
    return settings_updates, dotenv_updates


def apply_profile_to_settings(
    settings_data: dict[str, Any],
    updates: dict[str, str],
) -> dict[str, Any]:
    updated = dict(settings_data)
    env = dict(updated.get("env", {}))

    for live_key, backup_key in BACKUP_KEY_MAP.items():
        if live_key not in updates:
            continue
        current_value = env.get(live_key)
        next_value = updates[live_key]
        if current_value not in (None, "", next_value):
            env[backup_key] = str(current_value)

    env.update(updates)
    updated["env"] = env
    return updated


def update_dotenv_text(text: str, updates: dict[str, str]) -> str:
    if not updates:
        return text

    lines = text.splitlines()
    result: list[str] = []
    seen: set[str] = set()

    for line in lines:
        match = DOTENV_KEY.match(line)
        if not match:
            result.append(line)
            continue

        key = match.group(1)
        if key not in updates:
            result.append(line)
            continue

        if key in seen:
            continue

        result.append(f"{key}={_format_dotenv_value(updates[key])}")
        seen.add(key)

    missing_keys = [key for key in updates if key not in seen]
    if missing_keys:
        if result and result[-1] != "":
            result.append("")
        for key in missing_keys:
            result.append(f"{key}={_format_dotenv_value(updates[key])}")

    trailing_newline = "\n" if text.endswith("\n") or not text else ""
    return "\n".join(result) + trailing_newline


def switch_provider(
    config_path: Path,
    provider_name: str,
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    dotenv_path: Path,
    dry_run: bool = False,
) -> SwitchResult:
    config = load_switch_config(config_path)
    if provider_name not in config.providers:
        available = ", ".join(sorted(config.providers))
        raise ValueError(f"未知 provider: {provider_name}。可选值: {available}")

    profile = config.providers[provider_name]
    settings_updates, dotenv_updates = resolve_profile_env(profile)
    if not settings_updates and not dotenv_updates:
        raise ValueError(f"provider {provider_name} 没有可写入的配置")

    settings_backup_path: Path | None = None
    dotenv_backup_path: Path | None = None

    settings_data = read_settings(settings_path)
    next_settings = apply_profile_to_settings(settings_data, settings_updates)

    dotenv_text = dotenv_path.read_text(encoding="utf-8") if dotenv_path.exists() else ""
    next_dotenv_text = update_dotenv_text(dotenv_text, dotenv_updates)

    if not dry_run:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        dotenv_path.parent.mkdir(parents=True, exist_ok=True)

        settings_backup_path = _backup_file(settings_path)
        dotenv_backup_path = _backup_file(dotenv_path)

        _atomic_write(settings_path, json.dumps(next_settings, ensure_ascii=False, indent=2) + "\n")
        _atomic_write(dotenv_path, next_dotenv_text)

        write_switch_config(
            config_path,
            ProviderSwitchConfig(active=provider_name, providers=config.providers),
        )

    return SwitchResult(
        provider=provider_name,
        settings_path=settings_path,
        dotenv_path=dotenv_path,
        settings_backup_path=settings_backup_path,
        dotenv_backup_path=dotenv_backup_path,
        settings_updates=settings_updates,
        dotenv_updates=dotenv_updates,
    )


def init_profile_config(
    config_path: Path,
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    dotenv_path: Path,
    force: bool = False,
) -> ProviderSwitchConfig:
    if config_path.exists() and not force:
        raise FileExistsError(f"配置文件已存在: {config_path}")

    current = capture_current_profile("current", settings_path=settings_path, dotenv_path=dotenv_path)
    config = ProviderSwitchConfig(
        active="current",
        providers={
            "current": current,
            "example": build_example_profile(),
        },
    )
    write_switch_config(config_path, config)
    return config


def print_provider_list(config: ProviderSwitchConfig) -> None:
    active = config.active
    for name in sorted(config.providers):
        mark = "*" if name == active else " "
        description = config.providers[name].description or ""
        print(f"{mark} {name}  {description}".rstrip())


def read_current_snapshot(
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    dotenv_path: Path,
    config_path: Path = DEFAULT_PROFILE_PATH,
) -> CurrentSnapshot:
    active_profile: str | None = None
    if config_path.exists():
        active_profile = load_switch_config(config_path).active

    settings = read_settings(settings_path)
    settings_env = {
        key: str(value)
        for key, value in settings.get("env", {}).items()
        if key
        in {
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_BASE_URL",
            "_ANTHROPIC_AUTH_TOKEN",
            "_ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_ATTRIBUTION_HEADER",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
        }
        and value is not None
    }
    dotenv_values_map = _read_dotenv_map(dotenv_path)
    dotenv_env = {
        key: value
        for key, value in dotenv_values_map.items()
        if key
        in {
            "AGENT_PROVIDER",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_ATTRIBUTION_HEADER",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
        }
    }
    return CurrentSnapshot(
        active_profile=active_profile,
        settings_env=settings_env,
        dotenv_env=dotenv_env,
    )


def print_current_snapshot(
    *,
    settings_path: Path,
    dotenv_path: Path,
    config_path: Path,
) -> None:
    snapshot = read_current_snapshot(
        settings_path=settings_path,
        dotenv_path=dotenv_path,
        config_path=config_path,
    )
    if snapshot.active_profile:
        print(f"active profile: {snapshot.active_profile}")

    print(f"settings: {settings_path}")
    for key in (
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "_ANTHROPIC_AUTH_TOKEN",
        "_ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_ATTRIBUTION_HEADER",
    ):
        if key in snapshot.settings_env:
            print(f"  {key}={mask_secret(str(snapshot.settings_env[key]))}")

    print(f"dotenv: {dotenv_path}")
    for key in (
        "AGENT_PROVIDER",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_ATTRIBUTION_HEADER",
    ):
        if key in snapshot.dotenv_env:
            print(f"  {key}={mask_secret(snapshot.dotenv_env[key])}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="快速切换 Claude Code provider，并同步更新 ~/.claude/settings.json 与项目 .env",
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=DEFAULT_SETTINGS_PATH,
        help=f"Claude Code settings.json 路径，默认 {DEFAULT_SETTINGS_PATH}",
    )
    parser.add_argument(
        "--dotenv",
        type=Path,
        default=Path.cwd() / ".env",
        help="项目 .env 路径，默认当前目录下的 .env",
    )
    parser.add_argument(
        "--profiles",
        type=Path,
        default=DEFAULT_PROFILE_PATH,
        help=PROFILE_HELP,
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="从当前配置生成 provider 配置模板")
    init_parser.add_argument("--force", action="store_true", help="已存在时覆盖 provider 配置文件")

    subparsers.add_parser("list", help="列出可切换的 provider")
    subparsers.add_parser("current", help="打印当前 settings/.env 的 provider 信息")

    switch_parser = subparsers.add_parser("switch", help="切换到指定 provider")
    switch_parser.add_argument("provider", help="provider 名称")
    switch_parser.add_argument("--dry-run", action="store_true", help="只打印将要修改的内容，不真正写文件")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            config = init_profile_config(
                args.profiles,
                settings_path=args.settings,
                dotenv_path=args.dotenv,
                force=args.force,
            )
            print(f"已生成 provider 配置: {args.profiles}")
            print_provider_list(config)
            return 0

        if args.command == "list":
            print_provider_list(load_switch_config(args.profiles))
            return 0

        if args.command == "current":
            print_current_snapshot(
                settings_path=args.settings,
                dotenv_path=args.dotenv,
                config_path=args.profiles,
            )
            return 0

        if args.command == "switch":
            result = switch_provider(
                args.profiles,
                args.provider,
                settings_path=args.settings,
                dotenv_path=args.dotenv,
                dry_run=args.dry_run,
            )
            print(f"provider: {result.provider}")
            print(f"settings: {result.settings_path}")
            for key, value in result.settings_updates.items():
                print(f"  settings.{key}={mask_secret(value)}")
            print(f"dotenv: {result.dotenv_path}")
            for key, value in result.dotenv_updates.items():
                print(f"  dotenv.{key}={mask_secret(value)}")
            if args.dry_run:
                print("dry-run: 未写入文件")
            else:
                print(f"settings backup: {result.settings_backup_path or 'none'}")
                print(f"dotenv backup: {result.dotenv_backup_path or 'none'}")
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"错误: {exc}", file=sys.stderr)
        return 1

    parser.error("未知命令")
    return 2


def mask_secret(value: str) -> str:
    if not value:
        return "<empty>"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def _read_dotenv_map(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}

    values = dotenv_values(str(path))
    result: dict[str, str] = {}
    for key, value in values.items():
        if not key or value is None:
            continue
        result[str(key)] = str(value)
    return result


def _format_dotenv_value(value: str) -> str:
    if value == "":
        return "''"
    if SAFE_DOTENV_VALUE.fullmatch(value):
        return value
    return shlex.quote(value)


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S")


def _backup_file(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup_path = path.with_name(f"{path.name}.bak.{_timestamp()}")
    shutil.copy2(path, backup_path)
    return backup_path


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(content)
        temp_path = Path(handle.name)
    temp_path.replace(path)


if __name__ == "__main__":
    raise SystemExit(main())
