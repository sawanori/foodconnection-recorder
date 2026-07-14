"""
Tests for the Claude structured-outputs generation helper (task_003).

Mocks AsyncAnthropic.messages.stream and verifies:
  (a) 正常系で GenerationResult が返る
  (b) stop_reason=max_tokens → 再試行 → 成功
  (c) 再試行も max_tokens → ImageGenerationError
  (d) refusal → ImageGenerationError
  (e) temperature がリクエストに含まれない
  (f) モデルIDが config 値になる
"""
import json

import pytest

from app.config import settings
from app.services.replicator.base_image_generator import ImageGenerationError
from app.services.replicator.claude_image_generator import ClaudeImageGenerator


# ---------------------------------------------------------------------------
# Fakes for the AsyncAnthropic streaming API
# ---------------------------------------------------------------------------
class _FakeBlock:
    def __init__(self, text: str):
        self.type = "text"
        self.text = text


class _FakeUsage:
    def __init__(self, input_tokens: int = 100, output_tokens: int = 200):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _FakeMessage:
    def __init__(self, *, stop_reason: str, text: str = "", stop_details=None):
        self.stop_reason = stop_reason
        self.content = [_FakeBlock(text)] if text else []
        self.usage = _FakeUsage()
        self.stop_details = stop_details


class _FakeStream:
    def __init__(self, message: _FakeMessage):
        self._message = message

    async def get_final_message(self):
        return self._message


class _FakeStreamManager:
    """Async context manager mirroring AsyncMessageStreamManager."""

    def __init__(self, message: _FakeMessage):
        self._stream = _FakeStream(message)

    async def __aenter__(self):
        return self._stream

    async def __aexit__(self, *exc):
        return False


class _FakeMessages:
    """Records stream() kwargs and returns queued fake messages in order."""

    def __init__(self, messages):
        self._queue = list(messages)
        self.calls = []  # list of kwargs dicts

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        message = self._queue.pop(0)
        return _FakeStreamManager(message)


class _FakeAsyncClient:
    def __init__(self, messages):
        self.messages = _FakeMessages(messages)


def _make_generator(fake_messages) -> ClaudeImageGenerator:
    """Build a ClaudeImageGenerator with its async_client replaced by a fake."""
    # __new__ avoids constructing real Anthropic clients / requiring an API key.
    gen = ClaudeImageGenerator.__new__(ClaudeImageGenerator)
    gen.model = settings.GENERATOR_MODEL_ID
    gen.timeout = 900
    gen.client = None
    gen.async_client = _FakeAsyncClient(fake_messages)
    return gen


_VALID_JSON = json.dumps({"html": "<h1>ok</h1>", "css": "body{}", "js": "//x"})


# ---------------------------------------------------------------------------
# (a) Normal success
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_normal_success_returns_generation_result():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    result = await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    assert result == {"html": "<h1>ok</h1>", "css": "body{}", "js": "//x"}
    # Only one API call for the happy path.
    assert len(gen.async_client.messages.calls) == 1


# ---------------------------------------------------------------------------
# (b) max_tokens then retry succeeds
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_max_tokens_retry_then_success():
    gen = _make_generator([
        _FakeMessage(stop_reason="max_tokens", text=""),
        _FakeMessage(stop_reason="end_turn", text=_VALID_JSON),
    ])
    result = await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    assert result["html"] == "<h1>ok</h1>"
    # Two calls: initial + one retry.
    assert len(gen.async_client.messages.calls) == 2
    # The retry prompt has the concise hint appended.
    retry_blocks = gen.async_client.messages.calls[1]["messages"][0]["content"]
    retry_text = next(b["text"] for b in retry_blocks if b.get("type") == "text")
    assert "簡潔" in retry_text


# ---------------------------------------------------------------------------
# (c) retry also max_tokens -> error
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_max_tokens_twice_raises():
    gen = _make_generator([
        _FakeMessage(stop_reason="max_tokens", text=""),
        _FakeMessage(stop_reason="max_tokens", text=""),
    ])
    with pytest.raises(ImageGenerationError, match="max_tokens"):
        await gen._call_structured(
            system="sys",
            content_blocks=[{"type": "text", "text": "prompt"}],
            schema={"type": "object", "additionalProperties": False},
        )
    assert len(gen.async_client.messages.calls) == 2


# ---------------------------------------------------------------------------
# (d) refusal -> error
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_refusal_raises():
    gen = _make_generator([
        _FakeMessage(stop_reason="refusal", text="", stop_details={"category": "cyber"}),
    ])
    with pytest.raises(ImageGenerationError, match="refus"):
        await gen._call_structured(
            system="sys",
            content_blocks=[{"type": "text", "text": "prompt"}],
            schema={"type": "object", "additionalProperties": False},
        )
    # No retry on refusal.
    assert len(gen.async_client.messages.calls) == 1


# ---------------------------------------------------------------------------
# (e) temperature not in request
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_temperature_not_in_request():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    call = gen.async_client.messages.calls[0]
    assert "temperature" not in call
    assert "top_p" not in call
    assert "top_k" not in call
    # output_config carried in extra_body per structured-outputs API.
    assert call["extra_body"]["output_config"]["format"]["type"] == "json_schema"


# ---------------------------------------------------------------------------
# (f) model id from config
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_model_id_is_config_value():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    assert gen.async_client.messages.calls[0]["model"] == settings.GENERATOR_MODEL_ID
    assert settings.GENERATOR_MODEL_ID == "claude-opus-4-8"


# ---------------------------------------------------------------------------
# max_tokens default comes from config
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_max_tokens_default_from_config():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    assert gen.async_client.messages.calls[0]["max_tokens"] == settings.GENERATION_MAX_TOKENS


# ---------------------------------------------------------------------------
# _call_api_with_image routes through structured outputs
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_call_api_with_image_uses_structured():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    result = await gen._call_api_with_image("BASE64", "image/png", "prompt")
    assert result["css"] == "body{}"
    content = gen.async_client.messages.calls[0]["messages"][0]["content"]
    # First block is the image, second is the text prompt.
    assert content[0]["type"] == "image"
    assert content[0]["source"]["media_type"] == "image/png"
    assert content[1]["type"] == "text"


@pytest.mark.asyncio
async def test_call_api_with_image_no_system_when_disabled():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_api_with_image("BASE64", "image/png", "prompt", use_system_prompt=False)
    assert "system" not in gen.async_client.messages.calls[0]


# ---------------------------------------------------------------------------
# (task_004) Tiled single-shot path builds multiple image blocks
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_call_api_with_tiles_builds_multiple_image_blocks():
    """
    _call_api_with_tiles splits a tall image into several tiles and sends one
    text block (the tile notice) followed by ordered image blocks.
    """
    from PIL import Image

    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    # 973x6000 solid image -> tiled by the 2576px long-edge cap (>= 3 tiles).
    img = Image.new("RGB", (973, 6000), color="white")

    result = await gen._call_api_with_tiles(img, "PROMPT")
    assert result["html"] == "<h1>ok</h1>"

    content = gen.async_client.messages.calls[0]["messages"][0]["content"]
    text_blocks = [b for b in content if b.get("type") == "text"]
    image_blocks = [b for b in content if b.get("type") == "image"]

    # One text block with the tile notice + the original prompt.
    assert len(text_blocks) == 1
    assert "タイル" in text_blocks[0]["text"]
    assert "PROMPT" in text_blocks[0]["text"]
    # Multiple image blocks (one per tile), each a base64 source.
    assert len(image_blocks) >= 2
    for b in image_blocks:
        assert b["source"]["type"] == "base64"
        assert b["source"]["media_type"] in ("image/png", "image/jpeg")


@pytest.mark.asyncio
async def test_generate_from_image_tiles_on_oversized_page(tmp_path):
    """
    generate_from_image catches TileRequiredError from encoding and falls back
    to the tiled path, producing multiple image blocks in the request.
    """
    from PIL import Image

    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    # Noisy 973x7000 page: exceeds the default 3.6MB budget within the quality
    # floor (~4.06MB at scale 0.9 / q80), so the single-image encode raises
    # TileRequiredError -> tiling.
    noisy = Image.effect_noise((973, 7000), 90.0).convert("RGB")
    path = tmp_path / "oversized.png"
    noisy.save(path)

    result = await gen.generate_from_image(str(path))
    assert result["css"] == "body{}"

    content = gen.async_client.messages.calls[0]["messages"][0]["content"]
    image_blocks = [b for b in content if b.get("type") == "image"]
    text_blocks = [b for b in content if b.get("type") == "text"]
    assert len(image_blocks) >= 2, "oversized page must be sent as multiple tiles"
    assert len(text_blocks) == 1
