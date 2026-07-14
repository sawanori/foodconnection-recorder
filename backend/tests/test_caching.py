"""
Tests for task_013: prompt caching と usage/コスト計測。

モック AsyncAnthropic を用いて以下を検証する。
  (a) リクエストの system と content_blocks 中の最後の image ブロックに
      cache_control が付与される
  (b) usage 集計（UsageTotals）が複数呼び出しで加算される
  (c) reset_usage_totals() が効く
  (d) estimate_cost_usd() の計算が正しい
  (e) cache フィールド（cache_creation_input_tokens / cache_read_input_tokens）
      が usage に存在しない旧形式レスポンスでも例外を出さず 0 として扱われる
"""
import json

import pytest

from app.config import settings
from app.services.replicator.claude_image_generator import (
    CACHE_CREATION_MULTIPLIER,
    CACHE_READ_MULTIPLIER,
    OPUS_4_8_INPUT_PRICE_PER_MTOK,
    OPUS_4_8_OUTPUT_PRICE_PER_MTOK,
    ClaudeImageGenerator,
    UsageTotals,
    estimate_cost_usd,
    get_usage_totals,
    reset_usage_totals,
)


# ---------------------------------------------------------------------------
# Fakes (test_generator_api.py と同型。usage フィールドは可変にできるよう
# コンストラクタ引数化している)
# ---------------------------------------------------------------------------
class _FakeBlock:
    def __init__(self, text: str):
        self.type = "text"
        self.text = text


class _FakeUsage:
    """response.usage を模す。cache フィールドは include_cache_fields=False
    のとき属性自体を持たない（旧形式レスポンス相当）。"""

    def __init__(
        self,
        input_tokens: int = 100,
        output_tokens: int = 200,
        cache_creation_input_tokens: int = 0,
        cache_read_input_tokens: int = 0,
        include_cache_fields: bool = True,
    ):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        if include_cache_fields:
            self.cache_creation_input_tokens = cache_creation_input_tokens
            self.cache_read_input_tokens = cache_read_input_tokens
        # include_cache_fields=False の場合、意図的に属性を設定しない
        # （getattr(usage, "cache_creation_input_tokens", 0) で 0 になることを検証するため）。


class _FakeMessage:
    def __init__(self, *, stop_reason: str, text: str = "", usage=None, stop_details=None):
        self.stop_reason = stop_reason
        self.content = [_FakeBlock(text)] if text else []
        self.usage = usage if usage is not None else _FakeUsage()
        self.stop_details = stop_details


class _FakeStream:
    def __init__(self, message: _FakeMessage):
        self._message = message

    async def get_final_message(self):
        return self._message


class _FakeStreamManager:
    def __init__(self, message: _FakeMessage):
        self._stream = _FakeStream(message)

    async def __aenter__(self):
        return self._stream

    async def __aexit__(self, *exc):
        return False


class _FakeMessages:
    def __init__(self, messages):
        self._queue = list(messages)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        message = self._queue.pop(0)
        return _FakeStreamManager(message)


class _FakeAsyncClient:
    def __init__(self, messages):
        self.messages = _FakeMessages(messages)


def _make_generator(fake_messages) -> ClaudeImageGenerator:
    gen = ClaudeImageGenerator.__new__(ClaudeImageGenerator)
    gen.model = settings.GENERATOR_MODEL_ID
    gen.timeout = 900
    gen.client = None
    gen.async_client = _FakeAsyncClient(fake_messages)
    return gen


_VALID_JSON = json.dumps({"html": "<h1>ok</h1>", "css": "body{}", "js": "//x"})


@pytest.fixture(autouse=True)
def _reset_usage_totals_before_and_after():
    """各テストの前後でモジュールレベルの累積 usage をリセットし、
    テスト間の状態漏れを防ぐ（本ファイルはまさに usage 集計をテストするため、
    グローバル状態の隔離が特に重要）。"""
    reset_usage_totals()
    yield
    reset_usage_totals()


# ---------------------------------------------------------------------------
# (a) system と最後の image ブロックに cache_control が付与される
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_system_block_has_cache_control():
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="stable system prompt",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    call = gen.async_client.messages.calls[0]
    # system はブロック形式（リスト）で送られ、cache_control が付与されている。
    assert isinstance(call["system"], list)
    assert len(call["system"]) == 1
    system_block = call["system"][0]
    assert system_block["type"] == "text"
    assert system_block["text"] == "stable system prompt"
    assert system_block["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_last_image_block_has_cache_control_image_then_text():
    """image → text の通常順序でも、最後(かつ唯一)の image ブロックに
    cache_control が付与される。"""
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="sys",
        content_blocks=[
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
            },
            {"type": "text", "text": "prompt"},
        ],
        schema={"type": "object", "additionalProperties": False},
    )
    content = gen.async_client.messages.calls[0]["messages"][0]["content"]
    image_blocks = [b for b in content if b["type"] == "image"]
    text_blocks = [b for b in content if b["type"] == "text"]

    assert len(image_blocks) == 1
    assert image_blocks[0]["cache_control"] == {"type": "ephemeral"}
    # 元の image → text の相対順序が維持されている。
    assert content[0]["type"] == "image"
    assert content[-1]["type"] == "text"
    # text ブロックには cache_control が付与されない（可変ブロックのため）。
    assert "cache_control" not in text_blocks[0]


@pytest.mark.asyncio
async def test_last_of_multiple_image_blocks_gets_cache_control():
    """複数 image ブロックがある場合、最後の image ブロックのみに
    cache_control が付与される（先頭のブロックには付かない）。"""
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="sys",
        content_blocks=[
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "TILE1"},
            },
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "TILE2"},
            },
            {"type": "text", "text": "prompt"},
        ],
        schema={"type": "object", "additionalProperties": False},
    )
    content = gen.async_client.messages.calls[0]["messages"][0]["content"]
    image_blocks = [b for b in content if b["type"] == "image"]

    assert len(image_blocks) == 2
    assert "cache_control" not in image_blocks[0]
    assert image_blocks[1]["cache_control"] == {"type": "ephemeral"}
    assert image_blocks[1]["source"]["data"] == "TILE2"


@pytest.mark.asyncio
async def test_text_before_image_is_reordered_to_image_first():
    """text（可変・タイル通知等）が image より先に構築された場合でも、
    送信時には image が先頭、text が末尾になるよう並び替えられる。"""
    gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])
    await gen._call_structured(
        system="sys",
        # あえて逆順（text 先頭、image 後続）で渡す。
        content_blocks=[
            {"type": "text", "text": "tile notice + prompt"},
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
            },
        ],
        schema={"type": "object", "additionalProperties": False},
    )
    content = gen.async_client.messages.calls[0]["messages"][0]["content"]

    # 送信時は image が先頭、text が末尾に正されている。
    assert content[0]["type"] == "image"
    assert content[-1]["type"] == "text"
    # 唯一の image ブロック = 最後の image ブロックに cache_control が付く。
    assert content[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in content[-1]


# ---------------------------------------------------------------------------
# (b) usage 集計が複数呼び出しで加算される
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_usage_totals_accumulate_across_calls():
    gen = _make_generator(
        [
            _FakeMessage(
                stop_reason="end_turn",
                text=_VALID_JSON,
                usage=_FakeUsage(
                    input_tokens=1000,
                    output_tokens=500,
                    cache_creation_input_tokens=200,
                    cache_read_input_tokens=0,
                ),
            ),
            _FakeMessage(
                stop_reason="end_turn",
                text=_VALID_JSON,
                usage=_FakeUsage(
                    input_tokens=100,
                    output_tokens=50,
                    cache_creation_input_tokens=0,
                    cache_read_input_tokens=200,
                ),
            ),
        ]
    )

    await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt1"}],
        schema={"type": "object", "additionalProperties": False},
    )
    await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt2"}],
        schema={"type": "object", "additionalProperties": False},
    )

    totals = get_usage_totals()
    assert totals.input_tokens == 1100
    assert totals.output_tokens == 550
    assert totals.cache_creation_input_tokens == 200
    assert totals.cache_read_input_tokens == 200
    assert totals.call_count == 2


# ---------------------------------------------------------------------------
# (c) reset が効く
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_reset_usage_totals_clears_accumulated_state():
    gen = _make_generator(
        [
            _FakeMessage(
                stop_reason="end_turn",
                text=_VALID_JSON,
                usage=_FakeUsage(input_tokens=1000, output_tokens=500),
            ),
        ]
    )
    await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    assert get_usage_totals().call_count == 1

    reset_usage_totals()

    totals = get_usage_totals()
    assert totals.input_tokens == 0
    assert totals.output_tokens == 0
    assert totals.cache_creation_input_tokens == 0
    assert totals.cache_read_input_tokens == 0
    assert totals.call_count == 0


def test_reset_usage_totals_returns_fresh_instance_object():
    """reset 後に get_usage_totals() が新しい（別オブジェクトの）
    UsageTotals を返すこと（古い参照を保持していたコードが古い値を
    見続けないこと）を確認する。"""
    before = get_usage_totals()
    before.add(_FakeUsage(input_tokens=10, output_tokens=5))
    assert before.call_count == 1

    reset_usage_totals()
    after = get_usage_totals()

    assert after.call_count == 0
    assert after is not before


# ---------------------------------------------------------------------------
# (d) estimate_cost_usd の計算
# ---------------------------------------------------------------------------
def test_estimate_cost_usd_basic_calculation():
    totals = UsageTotals(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        call_count=1,
    )
    cost = estimate_cost_usd(totals)
    expected = OPUS_4_8_INPUT_PRICE_PER_MTOK + OPUS_4_8_OUTPUT_PRICE_PER_MTOK
    assert cost == pytest.approx(expected)


def test_estimate_cost_usd_with_cache_read_and_creation():
    totals = UsageTotals(
        input_tokens=0,
        output_tokens=0,
        cache_creation_input_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
        call_count=1,
    )
    cost = estimate_cost_usd(totals)
    expected = (
        OPUS_4_8_INPUT_PRICE_PER_MTOK * CACHE_CREATION_MULTIPLIER
        + OPUS_4_8_INPUT_PRICE_PER_MTOK * CACHE_READ_MULTIPLIER
    )
    assert cost == pytest.approx(expected)


def test_estimate_cost_usd_zero_totals_is_zero():
    assert estimate_cost_usd(UsageTotals()) == 0.0


def test_estimate_cost_usd_mixed_realistic_totals():
    """input/output/cache_read/cache_creation が全て非ゼロの現実的なケース。"""
    totals = UsageTotals(
        input_tokens=50_000,
        output_tokens=20_000,
        cache_creation_input_tokens=30_000,
        cache_read_input_tokens=100_000,
        call_count=3,
    )
    cost = estimate_cost_usd(totals)
    expected = (
        50_000 / 1_000_000 * OPUS_4_8_INPUT_PRICE_PER_MTOK
        + 20_000 / 1_000_000 * OPUS_4_8_OUTPUT_PRICE_PER_MTOK
        + 100_000 / 1_000_000 * OPUS_4_8_INPUT_PRICE_PER_MTOK * CACHE_READ_MULTIPLIER
        + 30_000 / 1_000_000 * OPUS_4_8_INPUT_PRICE_PER_MTOK * CACHE_CREATION_MULTIPLIER
    )
    assert cost == pytest.approx(expected)


# ---------------------------------------------------------------------------
# (e) cache フィールドが usage に無い旧形式レスポンスでも落ちない
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_legacy_usage_without_cache_fields_does_not_raise():
    """response.usage に cache_creation_input_tokens / cache_read_input_tokens
    属性が存在しない（旧 SDK バージョン等の）レスポンスでも例外を出さず、
    それらは 0 として加算される。"""
    legacy_usage = _FakeUsage(
        input_tokens=300,
        output_tokens=150,
        include_cache_fields=False,
    )
    assert not hasattr(legacy_usage, "cache_creation_input_tokens")
    assert not hasattr(legacy_usage, "cache_read_input_tokens")

    gen = _make_generator(
        [_FakeMessage(stop_reason="end_turn", text=_VALID_JSON, usage=legacy_usage)]
    )

    result = await gen._call_structured(
        system="sys",
        content_blocks=[{"type": "text", "text": "prompt"}],
        schema={"type": "object", "additionalProperties": False},
    )
    assert result["html"] == "<h1>ok</h1>"

    totals = get_usage_totals()
    assert totals.input_tokens == 300
    assert totals.output_tokens == 150
    assert totals.cache_creation_input_tokens == 0
    assert totals.cache_read_input_tokens == 0
    assert totals.call_count == 1


def test_usage_totals_add_with_none_usage_does_not_raise():
    """response.usage 自体が None の場合も落ちず、call_count のみ加算される。"""
    totals = UsageTotals()
    totals.add(None)
    assert totals.call_count == 1
    assert totals.input_tokens == 0
    assert totals.output_tokens == 0
    assert totals.cache_creation_input_tokens == 0
    assert totals.cache_read_input_tokens == 0
