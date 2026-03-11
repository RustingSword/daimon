# Daimon 任务干预功能设计

**日期**：2026-03-11
**目标**：在 daimon 框架中实现任务干预功能，支持用户在 agent 执行过程中进行取消、强制终止和实时干预

---

## 设计原则

1. **简化优先**：遵循 YAGNI 原则，只实现必要功能
2. **安全第一**：确保并发安全，防止竞态条件
3. **统一架构**：一个 Hook 适用于所有 provider
4. **零侵入**：不修改 provider 内部逻辑

---

## 核心架构

### 组件关系

```
用户消息 → Telegram Bot → MessageRouter
                              ↓
                    判断：新任务 or 干预？
                    ┌───────┴───────┐
                    ↓               ↓
            新任务（创建）    干预（处理）
                    ↓               ↓
            TaskRegistry ←─── Kill/Cancel/Steer
                    ↓
            Agent Runtime ←─ InterventionHook
                    ↓
            定期检查队列（非阻塞 + 限流）
                    ↓
            返回 HookAction（resume/fail）
```

### 三大核心组件

**1. TaskRegistry（任务注册表）**
- 管理所有运行中的任务
- 每个任务有独立的 `asyncio.Queue` 用于接收干预消息
- 维护 `chat_id → task_id` 映射
- 保存 `asyncio.Task` 引用用于强制终止
- **所有操作使用 `asyncio.Lock` 保护**

**2. MessageRouter（消息路由器）**
- 接收用户消息，判断是新任务还是干预
- 简单关键词匹配逻辑
- 将干预消息路由到对应处理

**3. InterventionHook（干预检查 Hook）**
- 在每个事件处理时非阻塞检查队列
- 限流机制：每 500ms 检查一次
- 返回对应的 `HookAction`

---

## 关键词设计

### 优雅停止（Cancel）
```
/cancel, /stop, 取消, 停止
```
- 通过 InterventionHook 优雅停止
- 等待当前操作完成后停止
- 所有 provider 支持

### 强制终止（Kill）
```
/kill, 强制停止
```
- 直接调用 `asyncio.Task.cancel()`
- 立即终止，不等待当前操作
- 用于紧急情况

### 实时干预（Steer）
```
任务运行中的其他消息
```
- Lite/Claude：通过 `resume_with_prompt` 注入新消息
- Codex：取消当前任务，用新消息重启

---

## 数据结构

```python
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import asyncio

class InterventionAction(Enum):
    CONTINUE = "continue"  # 继续执行（内部使用）
    CANCEL = "cancel"      # 优雅取消
    KILL = "kill"          # 强制终止
    STEER = "steer"        # 实时干预

@dataclass
class InterventionResult:
    action: InterventionAction
    message: str | None = None  # 用户的干预消息
    response: str | None = None  # 系统的回复

@dataclass
class RunningTask:
    task_id: str
    chat_id: str
    session_id: str
    provider: str  # "lite" | "claude" | "codex"
    status: str  # "running" | "cancelled" | "killed"
    intervention_queue: asyncio.Queue[InterventionResult]
    created_at: datetime
    description: str
    asyncio_task: asyncio.Task | None = None  # 用于 kill 操作
```

---

## 核心实现

### 1. TaskRegistry

```python
class TaskRegistry:
    """管理所有正在执行的任务"""

    def __init__(self):
        self._tasks: dict[str, RunningTask] = {}
        self._chat_to_task: dict[str, str] = {}
        self._lock = asyncio.Lock()  # 并发保护

    async def register_task(
        self,
        task_id: str,
        chat_id: str,
        session_id: str,
        provider: str,
        description: str,
    ) -> RunningTask:
        """注册新任务"""
        async with self._lock:
            task = RunningTask(
                task_id=task_id,
                chat_id=chat_id,
                session_id=session_id,
                provider=provider,
                status="running",
                intervention_queue=asyncio.Queue(),
                created_at=datetime.now(),
                description=description,
                asyncio_task=None,
            )
            self._tasks[task_id] = task
            self._chat_to_task[chat_id] = task_id
            return task

    async def set_asyncio_task(self, task_id: str, asyncio_task: asyncio.Task):
        """设置 asyncio task 引用（用于 kill）"""
        async with self._lock:
            task = self._tasks.get(task_id)
            if task:
                task.asyncio_task = asyncio_task

    async def kill_task(self, task_id: str):
        """强制终止任务"""
        async with self._lock:
            task = self._tasks.get(task_id)
            if task and task.asyncio_task:
                task.asyncio_task.cancel()
                task.status = "killed"

    async def unregister_task(self, task_id: str):
        """注销任务"""
        async with self._lock:
            task = self._tasks.pop(task_id, None)
            if task:
                self._chat_to_task.pop(task.chat_id, None)

    def get_task(self, task_id: str) -> RunningTask | None:
        """获取任务（无锁，只读操作）"""
        return self._tasks.get(task_id)

    def get_task_by_chat(self, chat_id: str) -> RunningTask | None:
        """根据 chat_id 获取任务（无锁，只读操作）"""
        task_id = self._chat_to_task.get(chat_id)
        return self._tasks.get(task_id) if task_id else None

    async def send_intervention(
        self,
        task_id: str,
        action: InterventionAction,
        message: str | None = None,
        response: str | None = None,
    ):
        """发送干预消息到任务队列"""
        task = self.get_task(task_id)
        if task:
            intervention = InterventionResult(
                action=action,
                message=message,
                response=response,
            )
            await task.intervention_queue.put(intervention)
```

### 2. MessageRouter

```python
class MessageRouter:
    """智能路由消息到新任务或干预队列"""

    # 关键词定义
    CANCEL_KEYWORDS = {"/cancel", "/stop", "取消", "停止", "cancel", "stop"}
    KILL_KEYWORDS = {"/kill", "强制停止"}

    def __init__(self, task_registry: TaskRegistry):
        self.task_registry = task_registry

    async def route_message(
        self,
        chat_id: str,
        text: str,
    ) -> tuple[str, str | None, str | None]:
        """
        路由消息

        返回：(message_type, task_id, extra_data)
        - message_type: "new_task" | "intervention" | "restart_with_steer"
        - task_id: 如果是 intervention，返回 task_id；否则 None
        - extra_data: 额外数据（如 steer 消息）
        """
        # 检查是否有正在执行的任务
        task = self.task_registry.get_task_by_chat(chat_id)

        if not task or task.status != "running":
            # 没有正在执行的任务 → 新任务
            return ("new_task", None, None)

        # 有正在执行的任务 → 判断干预类型
        action = self._determine_action(text)

        if action == InterventionAction.KILL:
            # 强制终止：直接 cancel asyncio task
            await self.task_registry.kill_task(task.task_id)
            return ("intervention", task.task_id, None)

        elif action == InterventionAction.CANCEL:
            # 优雅取消：通过队列发送消息
            await self.task_registry.send_intervention(
                task.task_id,
                action=InterventionAction.CANCEL,
                response="任务已取消",
            )
            return ("intervention", task.task_id, None)

        elif action == InterventionAction.STEER:
            # 实时干预
            if task.provider == "codex":
                # Codex 不支持实时干预，取消后重启
                await self.task_registry.send_intervention(
                    task.task_id,
                    action=InterventionAction.CANCEL,
                    response=None,
                )
                return ("restart_with_steer", task.task_id, text)
            else:
                # Lite 和 Claude 支持真正的 steer
                await self.task_registry.send_intervention(
                    task.task_id,
                    action=InterventionAction.STEER,
                    message=text,
                )
                return ("intervention", task.task_id, None)

        return ("new_task", None, None)

    def _determine_action(self, text: str) -> InterventionAction:
        """根据消息内容判断干预类型"""
        text_lower = text.strip().lower()

        # 强制终止关键词
        if text_lower in self.KILL_KEYWORDS:
            return InterventionAction.KILL

        # 优雅取消关键词
        if text_lower in self.CANCEL_KEYWORDS:
            return InterventionAction.CANCEL

        # 默认：实时干预
        return InterventionAction.STEER
```

### 3. InterventionHook

```python
class InterventionHook(ProviderHook):
    """
    干预检查 Hook - 在每个事件处理时检查干预消息

    适用于所有 provider：lite、claude、codex
    """

    def __init__(
        self,
        task_id: str,
        task_registry: TaskRegistry,
        *,
        check_interval: float = 0.5,
    ):
        self.task_id = task_id
        self.task_registry = task_registry
        self.check_interval = check_interval
        self._last_check_time = 0.0

    def on_event(
        self,
        event: NormalizedProviderEvent,
        context: HookContext,
    ) -> list[HookAction]:
        """在每个事件处理时检查干预消息"""

        # 限流：避免过于频繁检查
        current_time = time.time()
        if current_time - self._last_check_time < self.check_interval:
            return []

        self._last_check_time = current_time

        # 检查干预消息（非阻塞）
        task = self.task_registry.get_task(self.task_id)
        if not task:
            return []

        try:
            intervention = task.intervention_queue.get_nowait()

            if intervention.action == InterventionAction.CANCEL:
                # 优雅取消
                return [
                    HookAction.fail_run(
                        intervention.response or "任务已取消"
                    )
                ]

            elif intervention.action == InterventionAction.STEER:
                # 实时干预
                if context.provider == "codex":
                    # Codex 不支持 resume_with_prompt
                    return [
                        HookAction.fail_run(
                            "Codex 不支持实时干预，任务已取消"
                        )
                    ]
                else:
                    # Lite 和 Claude 支持 resume_with_prompt
                    return [
                        HookAction.resume_with_prompt(
                            f"[用户干预] {intervention.message}"
                        )
                    ]

        except asyncio.QueueEmpty:
            pass

        return []
```

---

## Provider Runtime 修改

### 新增异常类型

```python
class ResumeWithPrompt(Exception):
    """Hook 请求用新 prompt 恢复"""
    def __init__(self, prompt: str):
        self.prompt = prompt

class RunFailed(Exception):
    """Hook 请求失败"""
    def __init__(self, text: str):
        self.text = text
```

### LiteRuntime 修改

```python
async def _apply_hook_action(
    self,
    action: HookAction,
    progress_callback: ProgressCallback | None,
) -> None:
    if action.type == "resume_with_prompt":
        new_prompt = action.payload.get("prompt")
        raise ResumeWithPrompt(new_prompt)

    elif action.type == "fail_run":
        error_text = action.payload.get("text")
        raise RunFailed(error_text)

    # ... 其他现有逻辑 ...
```

### LiteAgent 修改

```python
async def run(
    self,
    prompt: str,
    session_id: str | None = None,
    force_tool: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> AgentResult:
    current_prompt = prompt
    max_resumes = 5

    for resume_count in range(max_resumes):
        try:
            result = await self._run_react_loop(...)
            return AgentResult(...)

        except ResumeWithPrompt as e:
            # 用新 prompt 恢复
            if resume_count >= max_resumes - 1:
                return AgentResult(
                    session_id=session_id,
                    response_text=f"任务已达到最大干预次数限制（{max_resumes}次）",
                    events=[], media=[], tts_text=None,
                )
            current_prompt = e.prompt
            continue

        except RunFailed as e:
            # 优雅失败
            return AgentResult(
                session_id=session_id,
                response_text=e.text,
                events=[], media=[], tts_text=None,
            )

        except asyncio.CancelledError:
            # 被强制终止（kill）
            return AgentResult(
                session_id=session_id,
                response_text="任务已被强制终止",
                events=[], media=[], tts_text=None,
            )
```

---

## Pipeline 集成

```python
class MessagePipeline:
    def __init__(self, ...):
        self.task_registry = TaskRegistry()
        self.message_router = MessageRouter(self.task_registry)

    async def process_message(self, chat_id: str, text: str):
        # 1. 路由消息
        message_type, task_id, extra_data = await self.message_router.route_message(
            chat_id, text
        )

        if message_type == "intervention":
            # 干预消息已处理
            logger.info(f"Intervention routed to task {task_id}")
            return

        if message_type == "restart_with_steer":
            # Codex 的 steer：取消后重启
            steer_message = extra_data
            await send_message(
                chat_id,
                "Codex 不支持实时干预，正在取消当前任务并用新指令重启..."
            )
            # 等待当前任务取消完成
            await self._wait_for_task_completion(task_id)
            # 用 steer 消息创建新任务
            text = steer_message

        # 2. 新任务：注册并执行
        task_id = str(uuid4())
        await self.task_registry.register_task(
            task_id=task_id,
            chat_id=chat_id,
            session_id=session_id,
            provider=provider,
            description=text[:50],
        )

        # 3. 创建 asyncio task 并保存引用
        asyncio_task = asyncio.create_task(
            self._run_agent_with_intervention(
                task_id, text, session_id, progress_callback
            )
        )
        await self.task_registry.set_asyncio_task(task_id, asyncio_task)

        # 4. 等待任务完成
        try:
            result = await asyncio_task
            await self.send_result(chat_id, result)
        except asyncio.CancelledError:
            await self.send_result(chat_id, "任务已被强制终止")
        finally:
            await self.task_registry.unregister_task(task_id)

    async def _run_agent_with_intervention(
        self,
        task_id: str,
        text: str,
        session_id: str,
        progress_callback,
    ):
        """运行 agent，注入 InterventionHook"""
        # 创建 InterventionHook
        def create_intervention_hook():
            return InterventionHook(task_id, self.task_registry)

        # 初始化 runtime（注入 hook）
        runtime = self._create_runtime(
            provider,
            hook_factories=[create_intervention_hook]
        )

        # 运行 agent
        return await runtime.run(text, session_id, progress_callback)
```

---

## 配置设计

```yaml
# config.sample.yaml

intervention:
  # 是否启用任务干预功能
  enabled: true

  # 干预检查间隔（秒）
  check_interval: 0.5
```

---

## 行为矩阵

| Provider | Cancel（优雅） | Kill（强制） | Steer（干预） |
|----------|--------------|-------------|--------------|
| **Lite** | ✅ fail_run | ✅ task.cancel() | ✅ resume_with_prompt |
| **Claude** | ✅ fail_run | ✅ task.cancel() | ✅ resume_with_prompt |
| **Codex** | ✅ fail_run | ✅ task.cancel() | ⚠️ 取消后重启 |

---

## 测试场景

### 场景 1：优雅取消
```
用户：帮我分析这个大文件
Agent：[开始执行...]
用户：取消
Agent：任务已取消
```

### 场景 2：强制终止
```
用户：帮我分析这个大文件
Agent：[执行中，某个 tool call 卡住了...]
用户：/kill
Agent：任务已被强制终止
```

### 场景 3：实时干预（Lite/Claude）
```
用户：帮我写一个 Python 脚本
Agent：[开始执行...]
用户：改成 JavaScript
Agent：[注入新消息] 好的，我改用 JavaScript 实现
```

### 场景 4：Codex 的干预
```
用户：帮我分析这个项目
Agent：[Codex 执行中...]
用户：只看 README
Agent：Codex 不支持实时干预，正在取消当前任务并用新指令重启...
Agent：[用新指令重新开始]
```

---

## 实施计划

### Phase 1：基础设施（1天）
- 创建 `daimon/execution/task_registry.py`
- 创建 `daimon/execution/message_router.py`
- 添加单元测试

### Phase 2：InterventionHook（0.5天）
- 创建 `daimon/agent/hooks/intervention.py`
- 添加单元测试

### Phase 3：Provider Runtime 修改（1天）
- 修改 LiteRuntime、ClaudeRuntime、CodexRuntime
- 支持 `resume_with_prompt` 和 `fail_run`
- 添加单元测试

### Phase 4：Pipeline 集成（0.5天）
- 修改消息处理流程
- 注入 InterventionHook
- 集成测试

### Phase 5：测试和文档（1天）
- 端到端测试
- 更新用户文档
- 更新配置示例

**总计：4天**

---

## 核心优势

1. **简化设计**：最小化配置，简单关键词匹配，无超时机制
2. **并发安全**：所有 TaskRegistry 操作加锁保护
3. **统一架构**：一个 InterventionHook 适用于所有 provider
4. **零侵入**：不修改 provider 内部逻辑
5. **可扩展**：可以轻松添加更多 hooks

---

## 下一步

1. 确认设计方案
2. 创建实施计划
3. 开始开发
