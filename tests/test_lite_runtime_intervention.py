import asyncio

import pytest

from daimon.agent.runtime import HookAction


@pytest.mark.asyncio
async def test_lite_runtime_queues_steer_instead_of_raising():
    """Test that LiteRuntime queues steer messages instead of raising ResumeWithPrompt"""
    from daimon.agent.lite_agent import LiteAgent
    from daimon.agent.runtime.lite import LiteRuntime
    from daimon.agent.tools.registry import AgentToolRegistry
    from daimon.config import LiteAgentConfig

    config = LiteAgentConfig(model="gpt-4", openai_api_key="test-key")
    tool_registry = AgentToolRegistry()
    lite_agent = LiteAgent(config, tool_registry)
    runtime = LiteRuntime(lite_agent, hook_factories=[])

    action = HookAction.resume_with_prompt("New prompt")
    steer_queue: asyncio.Queue[str] = asyncio.Queue()

    # Should NOT raise, should queue instead
    await runtime._apply_hook_action(action, None, steer_queue)

    assert steer_queue.qsize() == 1
    assert steer_queue.get_nowait() == "New prompt"


@pytest.mark.asyncio
async def test_lite_runtime_raises_run_failed():
    """Test that LiteRuntime raises RunFailed exception"""
    from daimon.agent.lite_agent import LiteAgent
    from daimon.agent.runtime.lite import LiteRuntime, RunFailed
    from daimon.agent.tools.registry import AgentToolRegistry
    from daimon.config import LiteAgentConfig

    config = LiteAgentConfig(model="gpt-4", openai_api_key="test-key")
    tool_registry = AgentToolRegistry()
    lite_agent = LiteAgent(config, tool_registry)
    runtime = LiteRuntime(lite_agent, hook_factories=[])

    action = HookAction.fail_run("Task failed")
    steer_queue: asyncio.Queue[str] = asyncio.Queue()

    with pytest.raises(RunFailed) as exc_info:
        await runtime._apply_hook_action(action, None, steer_queue)

    assert exc_info.value.text == "Task failed"


@pytest.mark.asyncio
async def test_lite_agent_handles_resume_with_prompt():
    """Test that LiteAgent can resume with new prompt (legacy fallback)"""
    from daimon.agent.lite_agent import LiteAgent
    from daimon.agent.runtime.lite import ResumeWithPrompt
    from daimon.agent.tools.registry import AgentToolRegistry
    from daimon.config import LiteAgentConfig

    config = LiteAgentConfig(model="gpt-4", openai_api_key="test-key")
    tool_registry = AgentToolRegistry()
    lite_agent = LiteAgent(config, tool_registry)

    # Mock the _run_react_loop to raise ResumeWithPrompt on first call, then succeed
    call_count = 0

    async def mock_run_react_loop(session_id, messages, progress_callback, *, get_pending_steers=None):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise ResumeWithPrompt("Continue with new context")
        # Second call succeeds
        from daimon.agent.lite_agent import _ReactLoopResult
        return _ReactLoopResult(final_text="Task completed", media=[], tts_text=None)

    lite_agent._run_react_loop = mock_run_react_loop

    result = await lite_agent.run("Initial prompt")
    assert result.response_text == "Task completed"
    assert call_count == 2


@pytest.mark.asyncio
async def test_lite_agent_handles_run_failed():
    """Test that LiteAgent handles RunFailed exception"""
    from daimon.agent.lite_agent import LiteAgent
    from daimon.agent.runtime.lite import RunFailed
    from daimon.agent.tools.registry import AgentToolRegistry
    from daimon.config import LiteAgentConfig

    config = LiteAgentConfig(model="gpt-4", openai_api_key="test-key")
    tool_registry = AgentToolRegistry()
    lite_agent = LiteAgent(config, tool_registry)

    # Mock the _run_react_loop to raise RunFailed
    async def mock_run_react_loop(session_id, messages, progress_callback, *, get_pending_steers=None):
        raise RunFailed("Task execution failed")

    lite_agent._run_react_loop = mock_run_react_loop

    result = await lite_agent.run("Test prompt")
    assert result.response_text == "Task execution failed"


@pytest.mark.asyncio
async def test_lite_agent_handles_cancelled_error():
    """Test that LiteAgent handles asyncio.CancelledError"""
    from daimon.agent.lite_agent import LiteAgent
    from daimon.agent.tools.registry import AgentToolRegistry
    from daimon.config import LiteAgentConfig

    config = LiteAgentConfig(model="gpt-4", openai_api_key="test-key")
    tool_registry = AgentToolRegistry()
    lite_agent = LiteAgent(config, tool_registry)

    # Mock the _run_react_loop to raise CancelledError
    async def mock_run_react_loop(session_id, messages, progress_callback, *, get_pending_steers=None):
        raise asyncio.CancelledError()

    lite_agent._run_react_loop = mock_run_react_loop

    result = await lite_agent.run("Test prompt")
    assert result.response_text == "任务已被强制终止"


@pytest.mark.asyncio
async def test_lite_agent_max_resumes_limit():
    """Test that LiteAgent respects max_resumes limit"""
    from daimon.agent.lite_agent import LiteAgent
    from daimon.agent.runtime.lite import ResumeWithPrompt
    from daimon.agent.tools.registry import AgentToolRegistry
    from daimon.config import LiteAgentConfig

    config = LiteAgentConfig(model="gpt-4", openai_api_key="test-key")
    tool_registry = AgentToolRegistry()
    lite_agent = LiteAgent(config, tool_registry)

    # Mock the _run_react_loop to always raise ResumeWithPrompt
    call_count = 0

    async def mock_run_react_loop(session_id, messages, progress_callback, *, get_pending_steers=None):
        nonlocal call_count
        call_count += 1
        raise ResumeWithPrompt(f"Resume attempt {call_count}")

    lite_agent._run_react_loop = mock_run_react_loop

    result = await lite_agent.run("Test prompt")
    assert "最大干预次数限制" in result.response_text
    assert call_count == 5  # Default max_resumes
