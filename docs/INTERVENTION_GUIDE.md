# Task Intervention Guide

## Overview

The task intervention feature allows you to interact with running agent tasks in real-time.

## Commands

### Cancel (Graceful Stop)

Stop the task gracefully, waiting for the current operation to complete:

- `/cancel`
- `/stop`
- `取消`
- `停止`

### Kill (Force Stop)

Immediately terminate the task, even if an operation is in progress:

- `/kill`
- `强制停止`

Use this for emergency situations when a task is stuck.

### Steer (Change Direction)

Send a new instruction to modify the task's direction:

Simply send any message while a task is running (that's not a cancel/kill command).

**Example:**
```
You: Write a Python script to process data
Agent: [starts working...]
You: Actually, make it in JavaScript instead
Agent: [adjusts direction and continues with JavaScript]
```

## Provider Support

| Provider | Cancel | Kill | Steer |
|----------|--------|------|-------|
| Lite     | ✅     | ✅   | ✅    |
| Claude   | ✅     | ✅   | ✅    |
| Codex    | ✅     | ✅   | ⚠️ Restart |

**Note:** Codex doesn't support real-time steering. When you send a steer message to a Codex task, it will cancel the current task and restart with your new instruction.

## Configuration

```yaml
intervention:
  enabled: true
  check_interval: 0.5  # How often to check for interventions (seconds)
```

## Examples

### Example 1: Cancel a Long Task

```
You: Analyze this large codebase
Agent: [starts analyzing...]
You: /cancel
Agent: Task cancelled
```

### Example 2: Force Kill a Stuck Task

```
You: Process this huge file
Agent: [processing... seems stuck]
You: /kill
Agent: Task forcefully terminated
```

### Example 3: Steer Mid-Execution

```
You: Create a REST API
Agent: [starts designing...]
You: Make it GraphQL instead
Agent: [User intervention] Okay, switching to GraphQL design
```

## Technical Details

- Interventions are checked every 0.5 seconds (configurable)
- Cancel waits for the current tool call to complete
- Kill immediately cancels the asyncio task
- Steer injects your message into the agent's conversation
