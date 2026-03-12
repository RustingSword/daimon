#!/usr/bin/env python
"""测试 session 摘要功能"""
import asyncio
import os
import sys
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
from daimon.summarizer import SessionSummarizer

load_dotenv()


async def test_summarizer():
    """测试摘要生成器"""
    print("=== 测试 SessionSummarizer ===\n")

    # 初始化
    summarizer = SessionSummarizer(
        model=os.getenv("LITE_AGENT_MODEL", "gemini-3.1-flash-lite-preview"),
        api_key=os.getenv("LITE_AGENT_API_KEY"),
        base_url=os.getenv("LITE_AGENT_BASE_URL"),
    )

    # 测试用例
    test_cases = [
        "帮我分析一下最近的 HN 热门文章",
        "写一个 Python 脚本来处理 CSV 文件",
        "解释一下 React 的 useEffect hook 是如何工作的",
        "帮我优化这段代码的性能",
        "",  # 空字符串测试
    ]

    for i, prompt in enumerate(test_cases, 1):
        print(f"测试 {i}: {prompt[:50]}...")
        summary = await summarizer.generate_summary(prompt)
        print(f"摘要: {summary}")
        print()


async def test_database():
    """测试数据库 schema"""
    print("=== 测试数据库 Schema ===\n")

    from daimon.config import load_config
    from daimon.storage import Storage

    config = load_config()
    storage = Storage(config.storage, default_provider="codex")

    try:
        await storage.connect()
        print("✅ 数据库连接成功")

        # 检查 session_history 表是否有 summary 字段
        conn = storage._require_conn()
        async with conn.execute("PRAGMA table_info(session_history);") as cursor:
            rows = await cursor.fetchall()
            columns = {row[1] for row in rows}
            if "summary" in columns:
                print("✅ session_history 表已包含 summary 字段")
            else:
                print("❌ session_history 表缺少 summary 字段")

        # 测试 update_session_summary 方法
        print("\n测试 update_session_summary 方法...")
        # 这里只是检查方法是否存在
        if hasattr(storage, "update_session_summary"):
            print("✅ update_session_summary 方法存在")
        else:
            print("❌ update_session_summary 方法不存在")

    finally:
        await storage.close()


async def main():
    """主测试函数"""
    print("开始测试 session 摘要功能\n")
    print("=" * 60)
    print()

    try:
        # 测试摘要生成器
        await test_summarizer()

        print("=" * 60)
        print()

        # 测试数据库
        await test_database()

        print()
        print("=" * 60)
        print("\n✅ 所有测试完成!")

    except Exception as e:
        print(f"\n❌ 测试失败: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
