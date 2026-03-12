#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from daimon.agent.tools.memory_tool import MemoryTool
from daimon.config import load_config
from daimon.memory import MemoryManager

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "config.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="daimon memory CLI")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Path to config.yaml")
    parser.add_argument("--json", action="store_true", help="Output JSON")

    subparsers = parser.add_subparsers(dest="action", required=True)

    search = subparsers.add_parser("search", help="Search memory")
    search.add_argument("--query", required=True, help="Search query")
    search.add_argument("--max-results", type=int, default=None, help="Maximum hits to return")

    read = subparsers.add_parser("read", help="Read exact lines from a memory file")
    read.add_argument("--path", required=True, help="Memory file path")
    read.add_argument("--from-line", type=int, default=None, help="1-based start line")
    read.add_argument("--lines", type=int, default=None, help="Number of lines to read")

    add = subparsers.add_parser("add", help="Append memory content")
    add.add_argument("--content", required=True, help="Memory content to append")
    add.add_argument("--scope", choices=["daily", "global"], default="daily", help="Write scope")
    add.add_argument("--title", default=None, help="Optional block title")
    add.add_argument("--block", action="store_true", help="Append as block for daily scope")

    subparsers.add_parser("status", help="Show index status")

    sync = subparsers.add_parser("sync", help="Rebuild memory index")
    sync.add_argument("--force", action="store_true", help="Force full rebuild")

    return parser


async def run_cli(args: argparse.Namespace) -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    config = load_config(args.config)
    memory = MemoryManager(config.memory)
    await memory.connect()
    try:
        tool = MemoryTool(memory)
        payload = {
            "action": args.action,
            "query": getattr(args, "query", None),
            "max_results": getattr(args, "max_results", None),
            "path": getattr(args, "path", None),
            "from_line": getattr(args, "from_line", None),
            "lines": getattr(args, "lines", None),
            "content": getattr(args, "content", None),
            "scope": getattr(args, "scope", None),
            "title": getattr(args, "title", None),
            "block": getattr(args, "block", None),
            "force": getattr(args, "force", None),
        }
        result = await tool.execute(**payload)
    finally:
        await memory.close()

    if args.json:
        print(
            json.dumps(
                {
                    "success": result.success,
                    "output": result.output,
                    "error": result.error,
                    "media": result.media,
                    "tts_text": result.tts_text,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif result.success:
        print(result.output)
    else:
        if result.output:
            print(result.output, file=sys.stderr)
        print(result.error or "unknown error", file=sys.stderr)

    return 0 if result.success else 1


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_cli(args)))


if __name__ == "__main__":
    main()
