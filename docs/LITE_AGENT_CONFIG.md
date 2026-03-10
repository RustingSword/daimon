# LiteAgent 配置示例

## 基础配置

```yaml
agent:
  provider: lite  # 使用 LiteAgent
  workspace_dir: ~/daimon/workspace

  lite:
    enabled: true
    openai_api_key: null  # 从 LITE_AGENT_API_KEY 读取
    openai_base_url: null  # 从 LITE_AGENT_BASE_URL 读取
    model: gpt-4o-mini  # 推荐使用便宜的模型

    # Agent Tools 配置
    enable_codex_tool: true
    enable_claude_code_tool: false
    enable_gemini_tool: false

    # 性能配置
    max_tokens: 4096
    temperature: 0.7
    timeout_seconds: 30
```

## 使用其他 OpenAI 兼容接口

### Azure OpenAI

```yaml
agent:
  lite:
    openai_api_key: null
    openai_base_url: https://your-resource.openai.azure.com/openai/deployments/your-deployment
    model: gpt-4
```

### Ollama（本地模型）

```yaml
agent:
  lite:
    openai_api_key: "ollama"  # Ollama 不需要真实的 API key
    openai_base_url: http://localhost:11434/v1
    model: llama3.1:8b
    timeout_seconds: 60  # 本地模型可能需要更长时间
```

### 国内 API（通义千问、智谱等）

```yaml
agent:
  lite:
    openai_api_key: null
    openai_base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
    model: qwen-turbo
```

## 工具配置

### 启用多个 Agent Tools

```yaml
agent:
  lite:
    enable_codex_tool: true
    enable_claude_code_tool: true
    enable_gemini_tool: false
```

### 性能调优

```yaml
agent:
  lite:
    model: gpt-4o-mini  # 简单任务用便宜模型
    max_tokens: 2048    # 减少 token 使用
    temperature: 0.5    # 降低随机性，提高一致性
    timeout_seconds: 15 # 缩短超时时间
```

## 使用示例

### 简单问答（LiteAgent 直接处理）

```
用户: 今天天气怎么样？
Daimon: [LiteAgent 直接回答，~1 秒]
```

### 复杂代码任务（自动调用 Codex）

```
用户: 帮我重构这个 Python 项目的架构
Daimon: [LiteAgent 判断需要 Codex，自动调用 execute_codex]
```

### 强制指定工具

```
用户: /codex 实现一个 web 应用
Daimon: [强制使用 Codex，跳过 LLM 判断]
```

## 环境变量

```bash
# LiteAgent 专用
export LITE_AGENT_API_KEY="sk-..."
export LITE_AGENT_BASE_URL="https://api.openai.com/v1"

# Azure OpenAI / 国内 API 等如果也走 LiteAgent，同样填到上面两个变量
```

## 性能对比

| 场景 | Codex CLI | LiteAgent |
|------|-----------|-----------|
| 简单问答 | ~3 秒 | ~1 秒 |
| 单文件代码 | ~5 秒 | ~2 秒 |
| 多文件重构 | ~2 分钟 | ~2 分钟（调用 Codex） |
| 内存占用 | ~100MB | ~50MB |

## 故障排查

### LiteAgent 无法启动

检查配置：
```bash
# 验证 LiteAgent 环境变量
echo $LITE_AGENT_API_KEY
echo $LITE_AGENT_BASE_URL

# 测试 API 连接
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
