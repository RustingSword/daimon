# LiteAgent 使用指南

## 概述

LiteAgent 是 Daimon 的轻量级 AI agent 实现，使用 OpenAI 兼容接口直接调用 LLM API，无 Agent SDK 开销。

## 特性

- ✅ **轻量高效**：直接 API 调用，启动时间 <100ms，内存占用 <50MB
- ✅ **Provider 兼容**：支持所有 OpenAI 兼容接口（OpenAI、Azure、Ollama、国内 API）
- ✅ **极简工具集**：Read/Write/Bash/Memory + 可扩展的 Agent Tools
- ✅ **混合模式**：Agent 自主判断 + 用户强制指定工具
- ✅ **可扩展**：支持多个 CLI agent（Codex、Claude Code、Gemini、Kimi 等）

## 快速开始

### 1. 配置

编辑 `config.yaml`：

```yaml
agent:
  provider: lite  # 使用 LiteAgent
  workspace_dir: ~/daimon/workspace

  lite:
    enabled: true
    openai_api_key: null
    openai_base_url: null
    model: gpt-4o-mini

    # Agent Tools
    enable_codex_tool: true
    enable_claude_code_tool: false
```

### 2. 设置环境变量

```bash
export LITE_AGENT_API_KEY="sk-..."
export LITE_AGENT_BASE_URL="https://api.openai.com/v1"
```

### 3. 启动 Daimon

```bash
./scripts/run.sh start
```

## 使用方式

### 简单问答（LiteAgent 直接处理）

```
用户: 今天天气怎么样？
Daimon: [LiteAgent 直接回答，~1 秒]
```

LiteAgent 会自动处理简单任务，无需调用外部 agent。

### 复杂代码任务（自动调用 Codex）

```
用户: 帮我重构这个 Python 项目的架构
Daimon: [LiteAgent 判断需要 Codex，自动调用 execute_codex]
```

LiteAgent 会根据任务复杂度自动决定是否调用 Codex。

### 强制指定工具

```
用户: /codex 实现一个 web 应用
Daimon: [强制使用 Codex，跳过 LLM 判断]
```

支持的命令前缀：
- `/codex` - 强制使用 Codex
- `/claude` - 强制使用 Claude Code（需要启用）
- `/gemini` - 强制使用 Gemini（需要启用）

## 工具系统

### 基础工具

LiteAgent 内置 4 个基础工具（参考 Pi Agent）：

1. **Read** - 读取文件内容
   ```
   read(path="config.yaml")
   read(path="large_file.txt", offset=100, limit=50)
   ```

2. **Write** - 创建或覆盖文件
   ```
   write(path="output.txt", content="Hello World")
   ```

3. **Bash** - 执行 shell 命令
   ```
   bash(command="ls -la")
   bash(command="python script.py", timeout=60)
   ```

4. **Memory** - 记忆管理
   ```
   memory(action="search", query="用户喜好")
   memory(action="add", content="用户喜欢喝咖啡")
   ```

### Agent Tools

可扩展的 Agent Tools 用于处理复杂任务：

1. **execute_codex** - 复杂代码任务
   - 多文件代码重构
   - 架构设计和实现
   - 复杂算法实现

2. **execute_claude_code** - Claude 特定能力（可选）

3. **execute_gemini** - Gemini 特定能力（可选）

## 配置选项

### Provider 配置

```yaml
agent:
  lite:
    # OpenAI 兼容接口
    openai_api_key: null
    openai_base_url: null
    model: gpt-4o-mini

    # Agent Tools
    enable_codex_tool: true
    enable_claude_code_tool: false
    enable_gemini_tool: false

    # 性能配置
    max_tokens: 4096
    temperature: 0.7
    timeout_seconds: 30
```

### 使用其他 Provider

#### Azure OpenAI

```yaml
agent:
  lite:
    openai_api_key: null  # 或直接写死到 config.yaml
    openai_base_url: https://your-resource.openai.azure.com/openai/deployments/your-deployment
    model: gpt-4
```

#### Ollama（本地模型）

```yaml
agent:
  lite:
    openai_api_key: "ollama"
    openai_base_url: http://localhost:11434/v1
    model: llama3.1:8b
    timeout_seconds: 60
```

#### 国内 API

```yaml
agent:
  lite:
    openai_api_key: null  # 或直接写死到 config.yaml
    openai_base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
    model: qwen-turbo
```

## 性能对比

| 场景 | Codex CLI | LiteAgent | 提升 |
|------|-----------|-----------|------|
| 简单问答 | ~3 秒 | ~1 秒 | **3x** |
| 单文件代码 | ~5 秒 | ~2 秒 | **2.5x** |
| 多文件重构 | ~2 分钟 | ~2 分钟 | 相同 |
| 内存占用 | ~100MB | ~50MB | **2x** |

## 故障排查

### LiteAgent 无法启动

1. 检查配置：
   ```bash
   cat config.yaml | grep -A 10 "lite:"
   ```

2. 验证 LiteAgent 环境变量：
   ```bash
   echo $LITE_AGENT_API_KEY
   echo $LITE_AGENT_BASE_URL
   ```

3. 测试 API 连接：
   ```bash
   curl "$LITE_AGENT_BASE_URL/models" \
     -H "Authorization: Bearer $LITE_AGENT_API_KEY"
   ```

### 工具调用失败

查看日志：
```bash
tail -f ~/.daimon/daimon.log | grep LiteAgent
```

### 性能问题

优化配置：
- 使用更快的模型（gpt-4o-mini）
- 减少 max_tokens
- 降低 temperature
- 缩短 timeout_seconds

## 架构设计

详细的架构设计文档：
- [设计文档](../docs/plans/2026-02-26-lite-agent-design.md)
- [配置指南](../docs/LITE_AGENT_CONFIG.md)

## 参考

- [Pi Agent](https://github.com/can1357/oh-my-pi) - 极简 agent 设计
- [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw) - Trait 驱动架构
- [OpenAI Function Calling](https://platform.openai.com/docs/guides/function-calling)
