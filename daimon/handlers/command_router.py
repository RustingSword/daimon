from __future__ import annotations

import html
import os
import subprocess
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

from daimon.agent import AgentManager
from daimon.event_bus import Event
from daimon.events import MAINTENANCE_REQUESTED
from daimon.execution import (
    COMMAND_NEW_DIRECT_PROFILE,
    ExecutionIngress,
    ExecutionIntent,
    ExecutionRequestFactory,
)
from daimon.memory import MemoryManager
from daimon.messaging.messenger import Messenger
from daimon.pipeline.compact import execute_compact
from daimon.pipeline.execution import (
    AgentExecutionRunner,
)
from daimon.provider_switch import (
    DEFAULT_PROFILE_PATH,
    DEFAULT_SETTINGS_PATH,
    init_profile_config,
    load_switch_config,
    read_current_snapshot,
    switch_provider,
)
from daimon.storage import Storage
from daimon.tasks import TaskStatusProvider
from daimon.verbosity import VerbosityManager

EventEnqueuer = Callable[[Event], Awaitable[None]]


class CommandRouter:
    def __init__(
        self,
        messenger: Messenger,
        storage: Storage,
        agent: AgentManager,
        memory: MemoryManager,
        workspace_dir: str,
        config_path: str | None,
        verbosity: VerbosityManager,
        enqueue_task: EventEnqueuer | None = None,
        task_status_provider: TaskStatusProvider | None = None,
        execution_runner: AgentExecutionRunner | None = None,
        execution_request_factory: ExecutionRequestFactory | None = None,
        enqueue_maintenance: EventEnqueuer | None = None,
        task_registry=None,
        provider_switch_profiles_path: str | Path | None = None,
        provider_switch_settings_path: str | Path | None = None,
    ) -> None:
        self._messenger = messenger
        self._storage = storage
        self._agent = agent
        self._memory = memory
        self._config_path = config_path
        self._verbosity = verbosity
        self._enqueue_task = enqueue_task
        self._task_status_provider = task_status_provider
        self._execution_runner = execution_runner
        self._request_factory = execution_request_factory or ExecutionRequestFactory(storage)
        self._enqueue_maintenance = enqueue_maintenance
        self._ingress = ExecutionIngress()
        self._task_registry = task_registry
        self._provider_switch_profiles_path = (
            Path(provider_switch_profiles_path).expanduser()
            if provider_switch_profiles_path is not None
            else DEFAULT_PROFILE_PATH
        )
        self._provider_switch_settings_path = (
            Path(provider_switch_settings_path).expanduser()
            if provider_switch_settings_path is not None
            else DEFAULT_SETTINGS_PATH
        )
        self._provider_switch_dotenv_path = Path(workspace_dir).expanduser() / ".env"

        self._handlers = {
            "start": self._cmd_start,
            "help": self._cmd_help,
            "restart": self._cmd_restart,
            "switch": self._cmd_switch,
            "new": self._cmd_new,
            "claude": self._cmd_claude,
            "codex": self._cmd_codex,
            "copilot": self._cmd_copilot,
            "compact": self._cmd_compact,
            "resume": self._cmd_resume,
            "verbosity": self._cmd_verbosity,
            "tasks": self._cmd_tasks,
            "cancel": self._cmd_cancel,
            "kill": self._cmd_kill,
        }

    async def handle(self, event: Event) -> None:
        chat_id = event.payload.get("chat_id")
        command = event.payload.get("command")
        args = event.payload.get("args", [])
        if not chat_id or not command:
            return
        await self._verbosity.ensure(chat_id)
        handler = self._handlers.get(command)
        if not handler:
            await self._messenger.send_markdown(chat_id, f"未知命令: `{command}`")
            return
        await handler(chat_id, args)

    async def _cmd_start(self, chat_id: str, args: list[str]) -> None:
        await self._messenger.send_markdown(chat_id, "你好，输入消息即可对话。")

    async def _cmd_help(self, chat_id: str, args: list[str]) -> None:
        await self._messenger.send_markdown(
            chat_id,
            "\n".join(
                [
                    "**可用命令**",
                    "- `/start` - 开始对话",
                    "- `/help` - 显示帮助",
                    "- `/restart` - 重启 Daimon 服务（执行 `./scripts/run.sh restart`）",
                    "- `/switch [init|list|current|<provider>]` - 切换 Claude Code provider",
                    "- `/new [-b codex|claude|lite|copilot] [任务]` - 新建会话（可指定后端）",
                    "- `/claude [任务]` - 新建 Claude 会话（等价于 `/new -b claude`）",
                    "- `/codex [任务]` - 新建 Codex 会话（等价于 `/new -b codex`）",
                    "- `/copilot [任务]` - 新建 Copilot 会话（等价于 `/new -b copilot`）",
                    "- `/compact` - 压缩对话历史并重置",
                    "- `/resume <id>` - 恢复历史会话（不带 id 会列出最近会话）",
                    "- `/verbosity <full|normal|compact|result|reset>` - 控制输出详细程度",
                    "- `/tasks` - 查看任务队列与正在处理的任务",
                    "",
                    "**任务干预**",
                    "- `/cancel` - 优雅地取消当前任务",
                    "- `/kill` - 强制停止当前任务",
                    "- 发送任意消息 - 实时引导任务方向（仅 Claude/Lite 支持）",
                    "",
                    "提示：每条消息前会显示会话 id 和所用的 agent，如 `> Session [12*] | Claude`。",
                ]
            ),
        )

    async def _cmd_new(self, chat_id: str, args: list[str]) -> None:
        provider_arg, task_text, parse_error = _parse_new_command_args(args)
        if parse_error:
            await self._messenger.send_markdown(chat_id, parse_error)
            return

        selected_provider: str | None = None
        if provider_arg:
            try:
                selected_provider = self._agent.resolve_provider(provider_arg)
            except ValueError:
                await self._messenger.send_markdown(
                    chat_id,
                    "后端无效，仅支持 `codex`、`claude`、`lite` 或 `copilot`。"
                    "\n用法：`/new [-b codex|claude|lite|copilot] [任务]`",
                )
                return

        run_provider = self._agent.resolve_provider(selected_provider)
        await self._storage.clear_session(chat_id)
        if not task_text:
            if selected_provider:
                await self._messenger.send_markdown(
                    chat_id,
                    "已创建新会话。后端参数仅在“随任务提交”时生效，" "请使用：`/new -b codex|claude|lite <任务>`",
                )
            else:
                await self._messenger.send_markdown(
                    chat_id,
                    f"已创建新会话，请发送新消息开始（默认后端：`{self._agent.default_provider}`）。",
                )
            return
        if self._enqueue_task:
            event = self._ingress.build_execution_requested(
                source="task",
                chat_id=str(chat_id),
                text=task_text,
                requested_provider=run_provider,
                force_new_session=True,
                execution_mode="background",
                created_at=datetime.now(timezone.utc),
            )
            await self._enqueue_task(event)
            await self._messenger.send_markdown(
                chat_id,
                f"任务已进入队列（后端：`{run_provider}`），开始执行后会提示会话 ID。",
                with_session_prefix=False,
            )
            return
        if self._execution_runner is None:
            raise RuntimeError("CommandRouter requires execution_runner for direct task execution")
        intent = ExecutionIntent(
            source="command_new",
            chat_id=chat_id,
            text=task_text,
            requested_provider=run_provider,
            force_new_session=True,
        )
        request = await self._request_factory.build(intent, COMMAND_NEW_DIRECT_PROFILE)
        await self._execution_runner.execute(request)

    async def _cmd_claude(self, chat_id: str, args: list[str]) -> None:
        """快捷命令：等价于 /new -b claude [任务]"""
        await self._cmd_new(chat_id, ["-b", "claude"] + args)

    async def _cmd_codex(self, chat_id: str, args: list[str]) -> None:
        """快捷命令：等价于 /new -b codex [任务]"""
        await self._cmd_new(chat_id, ["-b", "codex"] + args)

    async def _cmd_copilot(self, chat_id: str, args: list[str]) -> None:
        """快捷命令：等价于 /new -b copilot [任务]"""
        await self._cmd_new(chat_id, ["-b", "copilot"] + args)

    async def _cmd_compact(self, chat_id: str, args: list[str]) -> None:
        session = await self._storage.get_session(chat_id)
        if not session:
            await self._messenger.send_markdown(chat_id, "当前没有可压缩的会话。")
            return
        if self._enqueue_maintenance:
            await self._storage.clear_session(chat_id)
            event = Event(
                type=MAINTENANCE_REQUESTED,
                payload={
                    "action": "compact",
                    "chat_id": str(chat_id),
                    "thread_id": session.thread_id,
                    "session_id": session.session_id,
                    "provider": session.provider,
                },
                created_at=datetime.now(timezone.utc),
            )
            await self._enqueue_maintenance(event)
            await self._messenger.send_markdown(
                chat_id,
                "会话压缩已进入队列，完成后会提示。",
                with_session_prefix=False,
            )
            return
        await execute_compact(
            agent=self._agent,
            storage=self._storage,
            memory=self._memory,
            messenger=self._messenger,
            chat_id=str(chat_id),
            thread_id=str(session.thread_id),
            session_id=session.session_id,
            provider=session.provider,
            restore_on_failure=False,
        )

    async def _cmd_resume(self, chat_id: str, args: list[str]) -> None:
        if not args or not args[0].isdigit():
            sessions = await self._storage.list_sessions(chat_id, limit=5)
            if not sessions:
                await self._messenger.send_markdown(chat_id, "暂无可恢复的会话。")
                return
            active_session = await self._storage.get_session(chat_id)
            active_id = active_session.session_id if active_session else None
            lines = ["**用法**: `/resume <id>`", "**最近会话**:"]
            for session in sessions:
                ts = _format_local_time(session.last_active)
                marker = "*" if active_id == session.session_id else ""
                summary_text = f" - {session.summary}" if session.summary else ""
                lines.append(
                    f"- {session.session_id}{marker} [{session.provider}] (最后活动: {ts}){summary_text}"
                )
            await self._messenger.send_markdown(chat_id, "\n".join(lines))
            return

        session_id = int(args[0])
        record = await self._storage.activate_session(chat_id, session_id)
        if not record:
            await self._messenger.send_markdown(chat_id, f"未找到会话 ID: `{session_id}`")
            return
        await self._messenger.send_markdown(chat_id, f"已恢复会话（后端：`{record.provider}`）。")

    async def _cmd_verbosity(self, chat_id: str, args: list[str]) -> None:
        if not args:
            current = self._verbosity.get(chat_id)
            await self._messenger.send_markdown(
                chat_id,
                f"**当前 verbosity**: `{current}`\n" f"**用法**: `/verbosity full|normal|compact|result|reset`",
            )
            return

        action = args[0].strip().lower()
        if action in {"reset", "default"}:
            await self._verbosity.reset(chat_id)
            await self._messenger.send_markdown(
                chat_id,
                f"verbosity 已重置为默认值: `{self._verbosity.default}`",
            )
            return

        try:
            normalized = await self._verbosity.set(chat_id, args[0])
        except ValueError:
            await self._messenger.send_markdown(chat_id, "**用法**: `/verbosity full|normal|compact|result|reset`")
            return

        await self._messenger.send_markdown(chat_id, f"verbosity 已设置为: `{normalized}`")

    async def _cmd_restart(self, chat_id: str, args: list[str]) -> None:
        project_root = Path(__file__).resolve().parents[2]
        run_script = project_root / "scripts" / "run.sh"
        if not run_script.exists():
            await self._messenger.send_markdown(chat_id, f"未找到脚本: `{run_script}`")
            return
        if not os.access(run_script, os.X_OK):
            await self._messenger.send_markdown(chat_id, f"脚本不可执行: `{run_script}`")
            return

        env = os.environ.copy()
        if self._config_path:
            env["CONFIG_PATH"] = self._config_path
        try:
            restart_log = Path.home() / ".daimon" / "restart.log"
            restart_log.parent.mkdir(parents=True, exist_ok=True)
            with restart_log.open("ab") as log_file:
                process = subprocess.Popen(
                    [str(run_script), "restart"],
                    cwd=str(project_root),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=log_file,
                    start_new_session=True,
                )
        except Exception as exc:
            logger.exception("Failed to run restart command")
            await self._messenger.send_markdown(chat_id, f"重启失败: `{exc}`")
            return

        logger.info(
            "Restart command accepted from chat_id={}, restart process pid={}",
            chat_id,
            process.pid,
        )
        await self._messenger.send_markdown(
            chat_id,
            "收到重启命令，正在执行 `./scripts/run.sh restart`，约几秒后恢复。",
            with_session_prefix=False,
        )

    async def _cmd_switch(self, chat_id: str, args: list[str]) -> None:
        usage = (
            "**用法**\n"
            "- `/switch` - 查看当前状态与可用 provider\n"
            "- `/switch init [--force]` - 生成 provider 配置模板\n"
            "- `/switch list` - 列出可切换 provider\n"
            "- `/switch current` - 查看当前生效配置\n"
            "- `/switch <provider>` - 切换到指定 provider"
        )

        if not args:
            lines = [usage]
            try:
                lines.extend(self._render_switch_current_lines())
            except Exception as exc:
                logger.exception("Failed to read current provider switch snapshot")
                lines.extend(["", f"当前配置读取失败: `{exc}`"])
            try:
                lines.extend(["", *self._render_switch_list_lines()])
            except FileNotFoundError:
                lines.extend(
                    [
                        "",
                        f"未找到 provider 配置文件: `{self._provider_switch_profiles_path}`",
                        "先执行 `/switch init` 生成模板，再编辑其中的 provider 配置。",
                    ]
                )
            except Exception as exc:
                logger.exception("Failed to list provider switch profiles")
                lines.extend(["", f"provider 列表读取失败: `{exc}`"])
            await self._messenger.send_markdown(chat_id, "\n".join(lines), with_session_prefix=False)
            return

        action = args[0].strip().lower()
        if action == "init":
            force = any(token.strip().lower() in {"--force", "force"} for token in args[1:])
            try:
                config = init_profile_config(
                    self._provider_switch_profiles_path,
                    settings_path=self._provider_switch_settings_path,
                    dotenv_path=self._provider_switch_dotenv_path,
                    force=force,
                )
            except FileExistsError:
                await self._messenger.send_markdown(
                    chat_id,
                    f"provider 配置已存在：`{self._provider_switch_profiles_path}`\n"
                    "如需覆盖请使用：`/switch init --force`",
                    with_session_prefix=False,
                )
                return
            except Exception as exc:
                logger.exception("Failed to init provider switch profiles")
                await self._messenger.send_markdown(
                    chat_id,
                    f"初始化 provider 配置失败: `{exc}`",
                    with_session_prefix=False,
                )
                return

            lines = [
                f"已生成 provider 配置：`{self._provider_switch_profiles_path}`",
                "",
                *self._format_provider_lines(config),
                "",
                "请编辑其中的 provider 项后，再用 `/switch <provider>` 切换。",
            ]
            await self._messenger.send_markdown(chat_id, "\n".join(lines), with_session_prefix=False)
            return

        if action == "list":
            try:
                lines = self._render_switch_list_lines()
            except FileNotFoundError:
                await self._messenger.send_markdown(
                    chat_id,
                    f"未找到 provider 配置文件: `{self._provider_switch_profiles_path}`\n"
                    "先执行 `/switch init` 生成模板。",
                    with_session_prefix=False,
                )
                return
            except Exception as exc:
                logger.exception("Failed to list provider switch profiles")
                await self._messenger.send_markdown(
                    chat_id,
                    f"读取 provider 列表失败: `{exc}`",
                    with_session_prefix=False,
                )
                return
            await self._messenger.send_markdown(chat_id, "\n".join(lines), with_session_prefix=False)
            return

        if action == "current":
            try:
                lines = self._render_switch_current_lines()
            except Exception as exc:
                logger.exception("Failed to read current provider switch snapshot")
                await self._messenger.send_markdown(
                    chat_id,
                    f"读取当前 provider 状态失败: `{exc}`",
                    with_session_prefix=False,
                )
                return
            await self._messenger.send_markdown(chat_id, "\n".join(lines), with_session_prefix=False)
            return

        provider_name = action
        if action == "set":
            if len(args) < 2 or not args[1].strip():
                await self._messenger.send_markdown(
                    chat_id,
                    "缺少 provider 名称。\n用法：`/switch <provider>` 或 `/switch set <provider>`",
                    with_session_prefix=False,
                )
                return
            provider_name = args[1].strip()

        try:
            result = switch_provider(
                self._provider_switch_profiles_path,
                provider_name,
                settings_path=self._provider_switch_settings_path,
                dotenv_path=self._provider_switch_dotenv_path,
            )
            updated_default_provider = result.dotenv_updates.get("AGENT_PROVIDER")
            if updated_default_provider:
                with suppress(ValueError):
                    self._agent.set_default_provider(updated_default_provider)
        except FileNotFoundError:
            await self._messenger.send_markdown(
                chat_id,
                f"未找到 provider 配置文件: `{self._provider_switch_profiles_path}`\n"
                "先执行 `/switch init` 生成模板。",
                with_session_prefix=False,
            )
            return
        except Exception as exc:
            logger.exception("Failed to switch provider")
            await self._messenger.send_markdown(
                chat_id,
                f"切换 provider 失败: `{exc}`",
                with_session_prefix=False,
            )
            return

        lines = [
            f"已切换 provider：`{result.provider}`",
            f"- settings: `{result.settings_path}`",
            f"- dotenv: `{result.dotenv_path}`",
        ]
        if result.settings_backup_path:
            lines.append(f"- settings 备份: `{result.settings_backup_path}`")
        if result.dotenv_backup_path:
            lines.append(f"- dotenv 备份: `{result.dotenv_backup_path}`")
        lines.extend(
            [
                "",
                "新的 Claude 会话会读取这次更新后的配置。",
                "如果你同时改了默认后端，希望所有默认行为完全按新环境重载，可以再执行 `/restart`。",
            ]
        )
        await self._messenger.send_markdown(chat_id, "\n".join(lines), with_session_prefix=False)

    async def _cmd_tasks(self, chat_id: str, args: list[str]) -> None:
        if not self._task_status_provider:
            await self._messenger.send_markdown(chat_id, "任务状态功能未启用。")
            return
        snapshot = await self._task_status_provider.snapshot()
        rows: list[list[str]] = []
        total_pending = 0
        total_active = 0
        now = datetime.now(timezone.utc)

        for worker in snapshot.workers:
            pending = worker.pending
            total_pending += pending
            if not worker.active:
                rows.append([worker.name, str(pending), "0", "-", "-", "-"])
                continue
            total_active += len(worker.active)
            for idx, active in enumerate(worker.active):
                age = _format_age(now, active.started_at)
                name = worker.name if idx == 0 else ""
                pend = str(pending) if idx == 0 else ""
                session_id = str(active.session_id) if active.session_id else "-"
                rows.append([name, pend, "1", age, session_id, active.summary or "-"])
        table_html = _render_table_html(
            ["Worker", "Pending", "Active", "Age", "Session", "Task"],
            rows,
        )
        summary = f"总计：Pending {total_pending} / Active {total_active}"
        sections = [
            "<b>任务队列</b>",
            table_html,
            html.escape(summary),
        ]

        warm_sessions = [item for item in snapshot.runtimes if item.kind == "warm_session"]
        if warm_sessions:
            warm_rows = [
                [
                    item.provider.capitalize(),
                    item.state,
                    str(item.session_id or "-"),
                    _format_duration_seconds(item.idle_seconds),
                ]
                for item in warm_sessions
            ]
            warm_table = _render_table_html(
                ["Provider", "State", "Session", "Idle"],
                warm_rows,
            )
            sections.extend(
                [
                    "",
                    "<b>Warm Sessions</b>",
                    warm_table,
                    html.escape(f"总计：{len(warm_sessions)}"),
                ]
            )

        message = "\n".join(sections)
        await self._messenger.send_message(
            chat_id,
            message,
            parse_mode="HTML",
            with_session_prefix=False,
        )

    async def _cmd_cancel(self, chat_id: str, args: list[str]) -> None:
        """优雅地取消当前任务"""
        if not self._task_registry:
            await self._messenger.send_markdown(
                chat_id,
                "任务干预功能未启用（task_registry 未初始化）。",
            )
            return

        task = await self._task_registry.get_task_by_chat(chat_id)
        if not task:
            await self._messenger.send_markdown(
                chat_id,
                "当前没有正在运行的任务。",
            )
            return

        from daimon.execution.task_registry import InterventionAction

        success = await self._task_registry.send_intervention(
            task.task_id,
            action=InterventionAction.CANCEL,
            response="任务已取消",
        )

        if success:
            await self._messenger.send_markdown(
                chat_id,
                f"✅ 已发送取消请求到任务 `{task.task_id}`",
            )
        else:
            await self._messenger.send_markdown(
                chat_id,
                f"❌ 取消任务失败：任务 `{task.task_id}` 未找到",
            )

    async def _cmd_kill(self, chat_id: str, args: list[str]) -> None:
        """强制停止当前任务"""
        if not self._task_registry:
            await self._messenger.send_markdown(
                chat_id,
                "任务干预功能未启用（task_registry 未初始化）。",
            )
            return

        task = await self._task_registry.get_task_by_chat(chat_id)
        if not task:
            await self._messenger.send_markdown(
                chat_id,
                "当前没有正在运行的任务。",
            )
            return

        success = await self._task_registry.kill_task(task.task_id)

        if success:
            await self._messenger.send_markdown(
                chat_id,
                f"⚠️ 已强制停止任务 `{task.task_id}`",
            )
        else:
            await self._messenger.send_markdown(
                chat_id,
                f"❌ 强制停止失败：任务 `{task.task_id}` 未找到或无法停止",
            )

    def _render_switch_list_lines(self) -> list[str]:
        config = load_switch_config(self._provider_switch_profiles_path)
        return self._format_provider_lines(config)

    def _format_provider_lines(self, config) -> list[str]:
        lines = ["**可用 Provider**"]
        for name in sorted(config.providers):
            marker = " (active)" if config.active == name else ""
            description = config.providers[name].description or ""
            if description:
                lines.append(f"- `{name}`{marker} - {description}")
            else:
                lines.append(f"- `{name}`{marker}")
        return lines

    def _render_switch_current_lines(self) -> list[str]:
        snapshot = read_current_snapshot(
            settings_path=self._provider_switch_settings_path,
            dotenv_path=self._provider_switch_dotenv_path,
            config_path=self._provider_switch_profiles_path,
        )
        lines = ["**当前 Provider 状态**"]
        if snapshot.active_profile:
            lines.append(f"- active profile: `{snapshot.active_profile}`")

        dotenv_provider = snapshot.dotenv_env.get("AGENT_PROVIDER")
        if dotenv_provider:
            lines.append(f"- AGENT_PROVIDER: `{dotenv_provider}`")
        settings_base_url = snapshot.settings_env.get("ANTHROPIC_BASE_URL")
        if settings_base_url:
            lines.append(f"- settings ANTHROPIC_BASE_URL: `{settings_base_url}`")
        dotenv_base_url = snapshot.dotenv_env.get("ANTHROPIC_BASE_URL")
        if dotenv_base_url:
            lines.append(f"- .env ANTHROPIC_BASE_URL: `{dotenv_base_url}`")
        return lines


def _parse_new_command_args(args: list[str]) -> tuple[str | None, str, str | None]:
    provider: str | None = None
    idx = 0
    while idx < len(args):
        token = args[idx].strip()
        if token == "-b":
            if idx + 1 >= len(args):
                return (
                    None,
                    "",
                    "缺少后端值。\n用法：`/new [-b codex|claude|lite] [任务]`",
                )
            if provider is not None:
                return (
                    None,
                    "",
                    "后端参数重复。\n用法：`/new [-b codex|claude|lite] [任务]`",
                )
            provider = args[idx + 1].strip().lower()
            idx += 2
            continue
        break
    task_text = " ".join(args[idx:]).strip()
    if provider == "":
        return (
            None,
            "",
            "后端不能为空。\n用法：`/new [-b codex|claude|lite] [任务]`",
        )
    return provider, task_text, None


def _render_table_html(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def format_row(values: list[str]) -> str:
        return " | ".join(value.ljust(widths[idx]) for idx, value in enumerate(values))

    lines = [format_row(headers), "-+-".join("-" * width for width in widths)]
    lines.extend(format_row(row) for row in rows)
    return f"<pre>{html.escape('\n'.join(lines))}</pre>"


def _format_local_time(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().isoformat(sep=" ", timespec="minutes")


def _format_age(now: datetime, started_at: datetime) -> str:
    delta = max(0, int((now - started_at).total_seconds()))
    return _format_duration(delta)


def _format_duration_seconds(value: float | None) -> str:
    if value is None:
        return "-"
    return _format_duration(max(0, int(value)))


def _format_duration(delta: int) -> str:
    hours, remainder = divmod(delta, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}h{minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m{seconds:02d}s"
    return f"{seconds}s"
