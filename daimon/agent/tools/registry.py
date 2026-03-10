"""Agent 工具注册表"""

from __future__ import annotations

from daimon.agent.tools.base import AgentTool


class AgentToolRegistry:
    """Agent 工具注册表（可扩展）"""

    def __init__(self):
        self._tools: dict[str, AgentTool] = {}

    def register(self, tool: AgentTool):
        """注册工具"""
        self._tools[tool.name] = tool

    def get_tool(self, name: str) -> AgentTool | None:
        """获取工具"""
        return self._tools.get(name)

    def list_tools(self) -> list[AgentTool]:
        """列出所有工具"""
        return list(self._tools.values())

    def to_openai_tools(self) -> list[dict]:
        """转换为 OpenAI function calling 格式"""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.get_parameters_schema(),
                },
            }
            for tool in self._tools.values()
        ]
