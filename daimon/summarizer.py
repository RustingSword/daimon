from __future__ import annotations

import asyncio
import os
from typing import Optional

import httpx
from loguru import logger


class SessionSummarizer:
    """Session 摘要生成服务,使用 lite agent 的 LLM 配置"""

    def __init__(self, model: str, api_key: str | None = None, base_url: str | None = None) -> None:
        self._model = model
        self._api_key = api_key or os.getenv("LITE_AGENT_API_KEY", "")
        self._base_url = (base_url or os.getenv("LITE_AGENT_BASE_URL", "https://api.openai.com")).rstrip("/")
        self._timeout = 10.0
        self._max_retries = 1

    async def generate_summary(self, prompt: str) -> Optional[str]:
        """
        异步生成 session 摘要

        Args:
            prompt: 用户的初始 prompt

        Returns:
            简短摘要(3-8个词),如果失败返回 None
        """
        if not prompt or not prompt.strip():
            return None

        last_exc = None
        for attempt in range(self._max_retries + 1):
            try:
                summary = await self._call_llm(prompt)
                return summary
            except Exception as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(2.0)  # 重试间隔
                    continue
                exc_info = str(exc) or type(exc).__name__
                logger.warning("Failed to generate session summary (after {} attempts): {}", attempt + 1, exc_info)

        return None

    async def _call_llm(self, prompt: str) -> str:
        """调用 LLM API 生成摘要"""
        system_prompt = (
            "你是一个摘要生成助手。根据用户的任务描述,生成一个3-8个词的简短摘要,用于标识这个会话。"
            "只输出摘要本身,不要有任何其他内容。摘要应该简洁、准确地概括任务的核心内容。"
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"任务: {prompt[:500]}"},  # 限制长度
        ]

        headers = {
            "Content-Type": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        payload = {
            "model": self._model,
            "messages": messages,
            "max_tokens": 50,
            "temperature": 0.3,
        }

        # 确保 URL 不重复 /v1
        api_url = self._base_url
        if not api_url.endswith("/chat/completions"):
            if api_url.endswith("/v1"):
                api_url = f"{api_url}/chat/completions"
            else:
                api_url = f"{api_url}/v1/chat/completions"

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                api_url,
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()

        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        summary = content.strip()

        # 限制长度
        if len(summary) > 50:
            summary = summary[:47] + "..."

        return summary or "未命名会话"
