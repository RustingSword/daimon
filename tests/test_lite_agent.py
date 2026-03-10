"""LiteAgent 单元测试

覆盖点：
- 工具注册和基础工具行为
- ReAct 多步工具调用
- 会话上下文持久化与恢复
- 进度事件回调
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotenv import load_dotenv

from daimon.agent.lite_agent import LiteAgent
from daimon.agent.lite_provider import LiteAgentProvider
from daimon.agent.session import SessionManager
from daimon.agent.tools.base import AgentTool, AgentToolResult
from daimon.agent.tools.bash_tool import BashTool
from daimon.agent.tools.read_tool import ReadTool
from daimon.agent.tools.registry import AgentToolRegistry
from daimon.agent.tools.write_tool import WriteTool
from daimon.config import LiteAgentConfig

# 加载 .env 文件
load_dotenv()


class EchoTool(AgentTool):
    @property
    def name(self) -> str:
        return "echo_tool"

    @property
    def description(self) -> str:
        return "回显输入内容"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "输入文本"},
            },
            "required": ["text"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        text = str(kwargs.get("text", ""))
        return AgentToolResult(success=True, output=f"echo:{text}")


class TaskEchoTool(AgentTool):
    @property
    def name(self) -> str:
        return "task_echo"

    @property
    def description(self) -> str:
        return "回显 task 参数"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {"task": {"type": "string"}},
            "required": ["task"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        task = str(kwargs.get("task", ""))
        return AgentToolResult(success=True, output=f"task:{task}")


class BlockingEchoTool(AgentTool):
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def name(self) -> str:
        return "blocking_echo"

    @property
    def description(self) -> str:
        return "阻塞执行，方便测试中途落盘"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        text = str(kwargs.get("text", ""))
        self.started.set()
        await self.release.wait()
        return AgentToolResult(success=True, output=f"echo:{text}")


class SidecarTaskTool(AgentTool):
    def __init__(self, media_path: str, tts_text: str):
        self._media_path = media_path
        self._tts_text = tts_text

    @property
    def name(self) -> str:
        return "sidecar_task"

    @property
    def description(self) -> str:
        return "返回媒体/TTS sidecar 的 task 工具"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {"task": {"type": "string"}},
            "required": ["task"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        task = str(kwargs.get("task", ""))
        return AgentToolResult(
            success=True,
            output=f"task:{task}",
            media=[{"type": "document", "path": self._media_path}],
            tts_text=self._tts_text,
        )


class SidecarTextTool(AgentTool):
    def __init__(self, media_path: str, tts_text: str):
        self._media_path = media_path
        self._tts_text = tts_text

    @property
    def name(self) -> str:
        return "sidecar_text"

    @property
    def description(self) -> str:
        return "返回媒体/TTS sidecar 的 text 工具"

    def get_parameters_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        }

    async def execute(self, **kwargs) -> AgentToolResult:
        text = str(kwargs.get("text", ""))
        return AgentToolResult(
            success=True,
            output=f"echo:{text}",
            media=[{"type": "document", "path": self._media_path}],
            tts_text=self._tts_text,
        )


class RecordingSessionManager(SessionManager):
    def __init__(self, session_dir: str) -> None:
        super().__init__(session_dir)
        self.snapshots: list[list[dict]] = []

    def save_session(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        self.snapshots.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        super().save_session(session_id, messages)


class FakeCompletions:
    def __init__(self, responses: list[SimpleNamespace]):
        self._responses = responses
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("FakeCompletions has no more prepared responses")
        return self._responses.pop(0)


class FakeClient:
    def __init__(self, responses: list[SimpleNamespace]):
        self.completions = FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


def _tool_call(call_id: str, name: str, arguments: dict) -> SimpleNamespace:
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=json.dumps(arguments, ensure_ascii=False)),
    )


def _response(content: str | None = None, tool_calls: list[SimpleNamespace] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls or []),
            )
        ]
    )


def _assert_tool_turn_sequence_is_valid(messages: list[dict[str, Any]]) -> None:
    for i, message in enumerate(messages):
        role = message.get("role")
        if role == "assistant" and message.get("tool_calls"):
            prev_role = messages[i - 1].get("role") if i > 0 else None
            assert prev_role in {"user", "tool"}
        if role == "tool":
            j = i - 1
            while j >= 0 and messages[j].get("role") == "tool":
                j -= 1
            assert j >= 0
            prev = messages[j]
            assert prev.get("role") == "assistant"
            call_ids = {call.get("id") for call in prev.get("tool_calls", []) if isinstance(call, dict)}
            assert message.get("tool_call_id") in call_ids


def _find_session_file(session_root: Path, session_id: str) -> Path:
    matches = [*session_root.glob(f"**/{session_id}.jsonl"), *session_root.glob(f"**/{session_id}.json")]
    assert matches, f"session file not found: {session_id}"
    return max(matches, key=lambda item: item.stat().st_mtime)


def _read_session_messages(session_file: Path) -> list[dict[str, Any]]:
    if session_file.suffix == ".jsonl":
        messages: list[dict[str, Any]] = []
        with session_file.open("r", encoding="utf-8") as fp:
            for line in fp:
                raw = line.strip()
                if not raw:
                    continue
                item = json.loads(raw)
                if isinstance(item, dict):
                    messages.append(item)
        return messages

    data = json.loads(session_file.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        raw_messages = data.get("messages", [])
        if isinstance(raw_messages, list):
            return [item for item in raw_messages if isinstance(item, dict)]
        return []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


@pytest.fixture
def lite_config():
    """创建测试配置（从环境变量加载）"""
    return LiteAgentConfig(
        openai_api_key=os.getenv("LITE_AGENT_API_KEY", "test-key"),
        openai_base_url=os.getenv("LITE_AGENT_BASE_URL", "https://api.openai.com/v1"),
        model="gpt-4o-mini",
        enable_codex_tool=False,
        max_tokens=1024,
        temperature=0.2,
        timeout_seconds=30,
        react_max_steps=4,
        max_history_messages=20,
        max_observation_chars=2000,
    )


@pytest.fixture
def tool_registry():
    """创建工具注册表"""
    registry = AgentToolRegistry()
    registry.register(ReadTool())
    registry.register(WriteTool())
    registry.register(BashTool())
    return registry


def test_lite_agent_uses_dedicated_env_vars(monkeypatch, tool_registry):
    captured: dict[str, str | None] = {}

    class _FakeAsyncOpenAI:
        def __init__(self, *, api_key=None, base_url=None, **kwargs):
            del kwargs
            captured["api_key"] = api_key
            captured["base_url"] = base_url

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("LITE_AGENT_API_KEY", "lite-test-key")
    monkeypatch.setenv("LITE_AGENT_BASE_URL", "https://lite.example/v1")
    monkeypatch.setattr("daimon.agent.lite_agent.AsyncOpenAI", _FakeAsyncOpenAI)

    LiteAgent(
        LiteAgentConfig(openai_api_key=None, openai_base_url=None),
        tool_registry,
    )

    assert captured == {
        "api_key": "lite-test-key",
        "base_url": "https://lite.example/v1",
    }


def test_lite_agent_is_lite_chat_defaults_false(tool_registry):
    agent = LiteAgent(
        LiteAgentConfig(openai_api_key="test-key", openai_base_url="https://lite.example/v1"),
        tool_registry,
    )

    assert agent.is_lite_chat is False


def test_lite_agent_provider_passes_lite_chat_flag(monkeypatch):
    captured: dict[str, bool] = {}

    def _fake_create_lite_agent(self, is_lite_chat: bool = False):
        captured["is_lite_chat"] = is_lite_chat
        return object()

    monkeypatch.setattr(LiteAgentProvider, "_create_lite_agent", _fake_create_lite_agent)

    LiteAgentProvider(SimpleNamespace(), is_lite_chat=True)

    assert captured == {"is_lite_chat": True}


def test_load_config_applies_lite_agent_env_overrides(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
telegram:
  token: test-token
agent:
  workspace_dir: /tmp/workspace
  provider: lite
  lite: {}
storage:
  db_path: /tmp/daimon.db
  session_dir: /tmp/sessions
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("LITE_AGENT_API_KEY", "env-lite-key")
    monkeypatch.setenv("LITE_AGENT_BASE_URL", "https://env-lite.example/v1")

    from daimon.config import load_config

    config = load_config(config_path)

    assert config.agent.lite.openai_api_key == "env-lite-key"
    assert config.agent.lite.openai_base_url == "https://env-lite.example/v1"


def test_tool_registry(tool_registry):
    """测试工具注册"""
    assert tool_registry.get_tool("read") is not None
    assert tool_registry.get_tool("write") is not None
    assert tool_registry.get_tool("bash") is not None

    tools = tool_registry.list_tools()
    assert len(tools) == 3

    openai_tools = tool_registry.to_openai_tools()
    assert len(openai_tools) == 3
    assert openai_tools[0]["type"] == "function"
    assert "name" in openai_tools[0]["function"]
    assert "description" in openai_tools[0]["function"]


def test_lite_agent_creation(lite_config, tool_registry):
    """测试 LiteAgent 创建"""
    agent = LiteAgent(lite_config, tool_registry)
    assert agent.config == lite_config
    assert agent.tool_registry == tool_registry
    assert agent.system_prompt is not None


def test_session_file_is_compact_single_line_json(tmp_path: Path):
    session_root = tmp_path / "sessions"
    session_manager = SessionManager(str(session_root))
    session_manager.save_session("session-1", [{"role": "user", "content": "hello"}])

    session_file = _find_session_file(session_root, "session-1")
    payload = session_file.read_text(encoding="utf-8")
    today_parts = datetime.now().strftime("%Y/%m/%d").split("/")
    assert list(session_file.relative_to(session_root).parts[:3]) == today_parts
    assert session_file.suffix == ".jsonl"
    assert len(payload.splitlines()) == 1
    assert payload == '{"role":"user","content":"hello"}\n'


@pytest.mark.asyncio
async def test_react_multi_step_and_session_resume(tmp_path: Path, lite_config: LiteAgentConfig):
    """ReAct 能连续调用工具，并在下一轮恢复上下文。"""
    registry = AgentToolRegistry()
    registry.register(EchoTool())

    fake_client = FakeClient(
        responses=[
            _response(tool_calls=[_tool_call("call-1", "echo_tool", {"text": "first"})]),
            _response(content="第一轮完成"),
            _response(content="我记得上一轮你让我处理 first"),
        ]
    )
    session_manager = SessionManager(str(tmp_path / "sessions"))

    agent = LiteAgent(
        lite_config,
        registry,
        client=fake_client,
        session_manager=session_manager,
    )

    first = await agent.run("请调用工具并总结")
    assert first.response_text == "第一轮完成"
    assert first.session_id is not None

    session_file = _find_session_file(tmp_path / "sessions", first.session_id)
    payload_after_first = _read_session_messages(session_file)
    first_turn_user = next(msg for msg in payload_after_first if msg.get("role") == "user")
    first_turn_timestamp = first_turn_user.get("timestamp")
    assert isinstance(first_turn_timestamp, str)
    assert first_turn_timestamp

    # 同一个 session 继续对话
    second = await agent.run("你还记得我们上一轮做了什么吗？", session_id=first.session_id)
    assert "上一轮" in second.response_text
    assert second.session_id == first.session_id

    # 第二轮调用时，消息里应该包含第一轮用户消息，说明上下文恢复成功
    second_run_messages = fake_client.completions.calls[2]["messages"]
    first_turn_found = any(
        msg.get("role") == "user" and "请调用工具并总结" in str(msg.get("content", "")) for msg in second_run_messages
    )
    assert first_turn_found

    assert session_file.exists()
    payload_after_second = _read_session_messages(session_file)
    persisted_first_turn = next(
        msg
        for msg in payload_after_second
        if msg.get("role") == "user" and "请调用工具并总结" in str(msg.get("content", ""))
    )
    assert persisted_first_turn.get("timestamp") == first_turn_timestamp
    assert all(isinstance(msg.get("timestamp"), str) and msg.get("timestamp") for msg in payload_after_second)


@pytest.mark.asyncio
async def test_react_max_steps_guard(tmp_path: Path, lite_config: LiteAgentConfig):
    """超过 react_max_steps 后返回明确提示。"""
    config = replace(lite_config, react_max_steps=1)

    registry = AgentToolRegistry()
    registry.register(EchoTool())
    fake_client = FakeClient(
        responses=[
            _response(tool_calls=[_tool_call("call-1", "echo_tool", {"text": "loop"})]),
        ]
    )
    agent = LiteAgent(
        config,
        registry,
        client=fake_client,
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    result = await agent.run("测试步数上限")
    assert "步数上限" in result.response_text


@pytest.mark.asyncio
async def test_progress_callback_receives_thread_started(tmp_path: Path, lite_config: LiteAgentConfig):
    """run 开始时会发送 thread.started，便于上层创建 session。"""
    registry = AgentToolRegistry()
    fake_client = FakeClient(responses=[_response(content="ok")])
    agent = LiteAgent(
        lite_config,
        registry,
        client=fake_client,
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    events: list[dict] = []

    async def callback(event: dict):
        events.append(event)

    result = await agent.run("hello", progress_callback=callback)
    assert result.session_id is not None
    assert events
    assert events[0].get("type") == "thread.started"
    assert events[0].get("thread_id") == result.session_id


@pytest.mark.asyncio
async def test_lite_agent_suppresses_start_log_for_lite_chat(
    tmp_path: Path,
    lite_config: LiteAgentConfig,
    monkeypatch,
):
    log_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def _record_info(*args, **kwargs):
        log_calls.append((args, kwargs))

    monkeypatch.setattr("daimon.agent.lite_agent.logger.info", _record_info)

    agent = LiteAgent(
        lite_config,
        AgentToolRegistry(),
        client=FakeClient(responses=[_response(content="最终答案")]),
        session_manager=SessionManager(str(tmp_path / "sessions")),
        is_lite_chat=True,
    )

    result = await agent.run("hello")

    assert result.response_text == "最终答案"
    assert log_calls == []


@pytest.mark.asyncio
async def test_react_messages_are_flushed_incrementally(tmp_path: Path, lite_config: LiteAgentConfig):
    registry = AgentToolRegistry()
    blocking_tool = BlockingEchoTool()
    registry.register(blocking_tool)

    fake_client = FakeClient(
        responses=[
            _response(tool_calls=[_tool_call("call-1", "blocking_echo", {"text": "first"})]),
            _response(content="全部完成"),
        ]
    )
    session_manager = RecordingSessionManager(str(tmp_path / "sessions"))
    agent = LiteAgent(
        lite_config,
        registry,
        client=fake_client,
        session_manager=session_manager,
    )

    run_task = asyncio.create_task(agent.run("请调用工具并总结"))
    await blocking_tool.started.wait()

    assert session_manager.snapshots
    # 工具仍在执行时，session 文件中应已写入 user + assistant(tool_call)
    latest = session_manager.snapshots[-1]
    assert [msg.get("role") for msg in latest][-2:] == ["user", "assistant"]
    assert latest[-1].get("tool_calls")

    blocking_tool.release.set()
    result = await run_task
    assert result.response_text == "全部完成"

    final_messages = _read_session_messages(_find_session_file(tmp_path / "sessions", result.session_id))
    assert final_messages[-1]["role"] == "assistant"
    assert final_messages[-1]["content"] == "全部完成"


@pytest.mark.asyncio
async def test_force_tool_messages_are_flushed_incrementally(tmp_path: Path, lite_config: LiteAgentConfig):
    registry = AgentToolRegistry()
    registry.register(TaskEchoTool())
    session_manager = RecordingSessionManager(str(tmp_path / "sessions"))

    agent = LiteAgent(
        lite_config,
        registry,
        client=FakeClient(responses=[]),
        session_manager=session_manager,
    )

    result = await agent.run("立即执行", force_tool="task_echo")
    assert result.response_text == "task:立即执行"
    assert len(session_manager.snapshots) >= 2
    assert session_manager.snapshots[0][-1]["role"] == "user"
    assert session_manager.snapshots[-1][-1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_lite_agent_does_not_parse_deprecated_final_response_markers(
    tmp_path: Path,
    lite_config: LiteAgentConfig,
):
    report = tmp_path / "report.pdf"
    report.write_text("ok", encoding="utf-8")
    tts_open = "[" "T" "TS" "]"
    tts_close = "[/" "T" "TS" "]"
    file_marker = "send" "_to_user" ":///"
    content = f"{tts_open}这是语音摘要{tts_close}\n文字结论\n{file_marker}{report}"
    fake_client = FakeClient(responses=[_response(content=content)])

    agent = LiteAgent(
        lite_config,
        AgentToolRegistry(),
        client=fake_client,
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    result = await agent.run("请返回媒体和语音")
    assert result.response_text == content
    assert result.tts_text is None
    assert result.media == []


@pytest.mark.asyncio
async def test_force_tool_returns_sidecar_media_and_tts(tmp_path: Path, lite_config: LiteAgentConfig):
    report = tmp_path / "forced.pdf"
    report.write_text("ok", encoding="utf-8")

    registry = AgentToolRegistry()
    registry.register(SidecarTaskTool(str(report.resolve()), "强制工具语音"))

    agent = LiteAgent(
        lite_config,
        registry,
        client=FakeClient(responses=[]),
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    result = await agent.run("立即执行", force_tool="sidecar_task")
    assert result.response_text == "task:立即执行"
    assert result.tts_text == "强制工具语音"
    assert result.media == [{"type": "document", "path": str(report.resolve())}]


@pytest.mark.asyncio
async def test_react_collects_sidecar_media_and_tts_from_tool_calls(tmp_path: Path, lite_config: LiteAgentConfig):
    report = tmp_path / "react.pdf"
    report.write_text("ok", encoding="utf-8")

    registry = AgentToolRegistry()
    registry.register(SidecarTextTool(str(report.resolve()), "工具语音"))
    fake_client = FakeClient(
        responses=[
            _response(tool_calls=[_tool_call("call-1", "sidecar_text", {"text": "first"})]),
            _response(content="最终回答"),
        ]
    )

    agent = LiteAgent(
        lite_config,
        registry,
        client=fake_client,
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    result = await agent.run("请先调用工具再总结")
    assert result.response_text == "最终回答"
    assert result.tts_text == "工具语音"
    assert result.media == [{"type": "document", "path": str(report.resolve())}]


def test_trim_history_repairs_truncated_prefix(tmp_path: Path, lite_config: LiteAgentConfig):
    """历史被截断后，序列仍应满足 function-calling 轮次约束。"""
    registry = AgentToolRegistry()
    agent = LiteAgent(
        lite_config,
        registry,
        client=FakeClient(responses=[]),
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    history = [
        {"role": "assistant", "content": "旧回复（截断残留）"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "echo_tool", "arguments": '{"text":"hi"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "echo:hi"},
        {"role": "assistant", "content": "处理完成"},
        {"role": "user", "content": "继续"},
    ]

    trimmed = agent._sanitize_history_for_tool_calling(agent._trim_history(history))
    assert trimmed
    assert trimmed[0]["role"] == "user"
    _assert_tool_turn_sequence_is_valid(trimmed)


def test_trim_history_drops_incomplete_tool_turn(tmp_path: Path, lite_config: LiteAgentConfig):
    registry = AgentToolRegistry()
    agent = LiteAgent(
        lite_config,
        registry,
        client=FakeClient(responses=[]),
        session_manager=SessionManager(str(tmp_path / "sessions")),
    )

    history = [
        {"role": "user", "content": "请执行工具"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "echo_tool", "arguments": '{"text":"hi"}'},
                }
            ],
        },
        # 缺失 tool 响应，下一条直接进入 user，属于不完整轮次
        {"role": "user", "content": "算了，直接回答"},
    ]

    trimmed = agent._sanitize_history_for_tool_calling(agent._trim_history(history))
    assert [msg.get("role") for msg in trimmed] == ["user", "user"]
    _assert_tool_turn_sequence_is_valid(trimmed)


@pytest.mark.asyncio
async def test_read_tool():
    """测试 ReadTool"""
    tool = ReadTool()

    result = await tool.execute(path="pyproject.toml", limit=10)
    assert result.success
    assert "pyproject.toml" in result.output or "project" in result.output

    result = await tool.execute(path="nonexistent.txt")
    assert not result.success
    assert "not found" in result.error.lower()


@pytest.mark.asyncio
async def test_write_tool(tmp_path):
    """测试 WriteTool"""
    tool = WriteTool()

    test_file = tmp_path / "test.txt"
    result = await tool.execute(path=str(test_file), content="Hello World")
    assert result.success
    assert test_file.exists()
    assert test_file.read_text() == "Hello World"


@pytest.mark.asyncio
async def test_bash_tool():
    """测试 BashTool"""
    tool = BashTool()

    result = await tool.execute(command="echo Hello")
    assert result.success
    assert "Hello" in result.output

    result = await tool.execute(command="exit 1")
    assert not result.success
    assert "exit code 1" in result.error
