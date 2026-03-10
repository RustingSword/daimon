from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import TimedOut

from daimon.config import TTSConfig
from daimon.telegram.sender import TelegramSender


@pytest.mark.asyncio
async def test_telegram_sender_send_tts_uses_tts_service_and_voice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    voice_path = tmp_path / "voice.ogg"
    voice_path.write_bytes(b"ogg")

    class FakeBot:
        def __init__(self, token: str):
            captured["bot_token"] = token

        async def send_voice(self, *, chat_id: int, voice, reply_to_message_id: int | None = None):
            captured["send_kind"] = "voice"
            captured["chat_id"] = chat_id
            captured["reply_to_message_id"] = reply_to_message_id
            captured["filename"] = Path(voice.name).name
            return SimpleNamespace(message_id=42)

    class FakeTTSService:
        def __init__(self, config: TTSConfig, output_dir: str) -> None:
            captured["tts_config"] = config
            captured["output_dir"] = output_dir
            self.enabled = True

        async def synthesize(self, text: str) -> str:
            captured["text"] = text
            return str(voice_path)

    monkeypatch.setattr("daimon.telegram.sender.Bot", FakeBot)
    monkeypatch.setattr("daimon.telegram.sender.TTSService", FakeTTSService)

    sender = TelegramSender(bot_token="bot-token", default_chat_id=123456)
    result = await sender.send_tts(
        text="测试语音",
        reply_to_message_id=99,
        tts_config={
            "enabled": True,
            "voice": "voice-1",
            "rate": "+10%",
            "pitch": "+2Hz",
            "timeout_seconds": 12,
            "max_retries": 3,
            "retry_backoff_seconds": 1.25,
            "output_dir": str(tmp_path),
        },
    )

    assert result == {"success": True, "message_id": 42, "error": None}
    assert captured["bot_token"] == "bot-token"
    assert captured["send_kind"] == "voice"
    assert captured["chat_id"] == 123456
    assert captured["reply_to_message_id"] == 99
    assert captured["filename"] == "voice.ogg"
    assert captured["text"] == "测试语音"
    assert captured["output_dir"] == str(tmp_path)
    assert captured["tts_config"] == TTSConfig(
        enabled=True,
        voice="voice-1",
        rate="+10%",
        pitch="+2Hz",
        timeout_seconds=12,
        max_retries=3,
        retry_backoff_seconds=1.25,
        output_dir=str(tmp_path),
    )


@pytest.mark.asyncio
async def test_telegram_sender_send_tts_uses_audio_for_mp3(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}
    audio_path = tmp_path / "voice.mp3"
    audio_path.write_bytes(b"mp3")

    class FakeBot:
        def __init__(self, token: str):
            captured["bot_token"] = token

        async def send_audio(self, *, chat_id: int, audio, reply_to_message_id: int | None = None):
            captured["send_kind"] = "audio"
            captured["chat_id"] = chat_id
            captured["reply_to_message_id"] = reply_to_message_id
            captured["filename"] = Path(audio.name).name
            return SimpleNamespace(message_id=84)

        async def send_voice(self, *, chat_id: int, voice, reply_to_message_id: int | None = None):
            raise AssertionError("mp3 should be sent via send_audio")

    class FakeTTSService:
        def __init__(self, config: TTSConfig, output_dir: str) -> None:
            del config, output_dir
            self.enabled = True

        async def synthesize(self, text: str) -> str:
            captured["text"] = text
            return str(audio_path)

    monkeypatch.setattr("daimon.telegram.sender.Bot", FakeBot)
    monkeypatch.setattr("daimon.telegram.sender.TTSService", FakeTTSService)

    sender = TelegramSender(bot_token="bot-token", default_chat_id=123456)
    result = await sender.send_tts(text="测试 MP3")

    assert result == {"success": True, "message_id": 84, "error": None}
    assert captured["send_kind"] == "audio"
    assert captured["chat_id"] == 123456
    assert captured["reply_to_message_id"] is None
    assert captured["filename"] == "voice.mp3"
    assert captured["text"] == "测试 MP3"


@pytest.mark.asyncio
async def test_telegram_sender_send_tts_falls_back_when_output_dir_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class FakeBot:
        def __init__(self, token: str):
            captured["bot_token"] = token

        async def send_audio(self, *, chat_id: int, audio, reply_to_message_id: int | None = None):
            captured["send_kind"] = "audio"
            captured["chat_id"] = chat_id
            captured["reply_to_message_id"] = reply_to_message_id
            captured["filename"] = Path(audio.name).name
            return SimpleNamespace(message_id=128)

    class FakeTTSService:
        def __init__(self, config: TTSConfig, output_dir: str) -> None:
            captured["tts_config"] = config
            captured["output_dir"] = output_dir
            self.enabled = True

        async def synthesize(self, text: str) -> str:
            captured["text"] = text
            path = Path(captured["output_dir"]) / "voice.mp3"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"mp3")
            return str(path)

    monkeypatch.setattr("daimon.telegram.sender.Bot", FakeBot)
    monkeypatch.setattr("daimon.telegram.sender.TTSService", FakeTTSService)

    sender = TelegramSender(bot_token="bot-token", default_chat_id=123456)
    result = await sender.send_tts(
        text="测试空目录",
        tts_config={
            "voice": "voice-1",
            "rate": "+10%",
            "pitch": "+2Hz",
            "output_dir": None,
        },
    )

    assert result == {"success": True, "message_id": 128, "error": None}
    assert captured["bot_token"] == "bot-token"
    assert captured["send_kind"] == "audio"
    assert captured["chat_id"] == 123456
    assert captured["reply_to_message_id"] is None
    assert captured["filename"] == "voice.mp3"
    assert captured["text"] == "测试空目录"
    assert captured["output_dir"] == str(Path("~/.daimon/tts").expanduser())
    assert captured["tts_config"] == TTSConfig(
        enabled=True,
        voice="voice-1",
        rate="+10%",
        pitch="+2Hz",
        timeout_seconds=30,
        max_retries=1,
        retry_backoff_seconds=0.5,
        output_dir=str(Path("~/.daimon/tts").expanduser()),
    )


@pytest.mark.asyncio
async def test_telegram_sender_send_text_retries_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeBot:
        def __init__(self, token: str):
            del token
            self.calls = 0

        async def send_message(self, **kwargs):
            del kwargs
            self.calls += 1
            if self.calls == 1:
                raise TimedOut("timed out")
            return SimpleNamespace(message_id=256)

    sleep_mock = AsyncMock()
    monkeypatch.setattr("daimon.telegram.sender.Bot", FakeBot)
    monkeypatch.setattr("daimon.telegram.send_core.asyncio.sleep", sleep_mock)

    sender = TelegramSender(bot_token="bot-token", default_chat_id=123456)
    result = await sender.send_text("hello")

    assert result == {"success": True, "message_id": 256, "error": None}
    assert sender.bot.calls == 2
    sleep_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_telegram_sender_send_file_retries_on_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report = tmp_path / "report.pdf"
    report.write_bytes(b"pdf")

    class FakeBot:
        def __init__(self, token: str):
            del token
            self.calls = 0

        async def send_document(self, **kwargs):
            document = kwargs["document"]
            self.calls += 1
            assert Path(document.name).name == "report.pdf"
            if self.calls == 1:
                raise TimedOut("timed out")
            return SimpleNamespace(message_id=512)

    sleep_mock = AsyncMock()
    monkeypatch.setattr("daimon.telegram.sender.Bot", FakeBot)
    monkeypatch.setattr("daimon.telegram.send_core.asyncio.sleep", sleep_mock)

    sender = TelegramSender(bot_token="bot-token", default_chat_id=123456)
    result = await sender.send_file([str(report)])

    assert result == {"success": True, "message_ids": [512], "error": None}
    assert sender.bot.calls == 2
    sleep_mock.assert_awaited_once()
