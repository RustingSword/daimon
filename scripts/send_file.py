#!/usr/bin/env python3
"""Send files to Telegram - CLI wrapper"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from daimon.config import load_config
from daimon.telegram.sender import TelegramSender


async def main():
    parser = argparse.ArgumentParser(description="Send files to Telegram")
    parser.add_argument(
        "--files",
        nargs="+",
        required=True,
        help="File paths to send (can specify multiple)",
    )
    parser.add_argument(
        "--chat-id",
        type=int,
        help="Target chat ID (optional, uses default from config)",
    )
    parser.add_argument(
        "--caption",
        help="File caption (optional)",
    )
    parser.add_argument(
        "--reply-to",
        type=int,
        help="Reply to message ID (optional)",
    )

    args = parser.parse_args()

    # Load config
    try:
        config_path = Path(__file__).parent.parent / "config.yaml"
        config = load_config(config_path)
        bot_token = config.telegram.token
        default_chat_id = config.telegram.startup_chat_id
    except Exception as e:
        print(json.dumps({"success": False, "message_ids": [], "error": f"Failed to load config: {e}"}))
        sys.exit(1)

    # Create sender
    sender = TelegramSender(bot_token=bot_token, default_chat_id=default_chat_id)

    # Send files with progress output
    total = len(args.files)
    for i, f in enumerate(args.files, 1):
        size_mb = Path(f).stat().st_size / (1024 * 1024) if Path(f).exists() else 0
        print(f"[{i}/{total}] Uploading {Path(f).name} ({size_mb:.1f}MB)...", flush=True)

    result = await sender.send_file(
        files=args.files,
        chat_id=args.chat_id,
        caption=args.caption,
        reply_to_message_id=args.reply_to,
    )

    # Output result as JSON
    if result["success"]:
        print(f"All {total} file(s) sent successfully.", flush=True)
    print(json.dumps(result, ensure_ascii=False))

    # Exit with appropriate code
    sys.exit(0 if result["success"] else 1)


if __name__ == "__main__":
    asyncio.run(main())
