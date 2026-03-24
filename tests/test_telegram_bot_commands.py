from types import SimpleNamespace

import pytest

from daimon.config_models import TelegramConfig
from daimon.events import TELEGRAM_COMMAND, TELEGRAM_SEND
from daimon.telegram.bot import KNOWN_COMMANDS, TelegramBot


class _FakeEventBus:
    def __init__(self) -> None:
        self.subscriptions: list[tuple[str, object]] = []
        self.published: list[tuple[str, dict]] = []

    def subscribe(self, event_type: str, handler) -> None:
        self.subscriptions.append((event_type, handler))

    async def publish(self, event_type: str, payload: dict) -> None:
        self.published.append((event_type, payload))


@pytest.mark.asyncio
async def test_unknown_command_is_forwarded_to_command_router():
    event_bus = _FakeEventBus()
    bot = TelegramBot(TelegramConfig(token="test-token"), event_bus)
    update = SimpleNamespace(
        message=SimpleNamespace(text="/stop now", message_id=42),
        effective_chat=SimpleNamespace(id=100),
        effective_user=SimpleNamespace(id=200),
    )

    await bot._handle_unknown_command(update, None)

    assert event_bus.subscriptions[0][0] == TELEGRAM_SEND
    assert event_bus.published == [
        (
            TELEGRAM_COMMAND,
            {
                "chat_id": "100",
                "user_id": "200",
                "command": "stop",
                "args": ["now"],
                "raw_text": "/stop now",
                "message_id": 42,
            },
        )
    ]


@pytest.mark.asyncio
async def test_known_command_is_ignored_by_unknown_command_handler():
    event_bus = _FakeEventBus()
    bot = TelegramBot(TelegramConfig(token="test-token"), event_bus)
    update = SimpleNamespace(
        message=SimpleNamespace(text="/cancel", message_id=42),
        effective_chat=SimpleNamespace(id=100),
        effective_user=SimpleNamespace(id=200),
    )

    await bot._handle_unknown_command(update, None)

    assert event_bus.published == []


def test_switch_command_is_registered() -> None:
    assert "switch" in KNOWN_COMMANDS
