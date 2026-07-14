"""
Claude画像ベースジェネレーター

Anthropic SDK (AsyncAnthropic) の Vision 機能を使用してスクリーンショット画像から
HTML/CSS/JS を生成します。動画入力にも対応しています。

task_003: モデルを claude-opus-4-8 に更新し、全生成呼び出しをストリーミング +
structured outputs (output_config.format) 経由の共通ヘルパー _call_structured に集約。
temperature 等のサンプリングパラメータは opus-4-8 では 400 になるため送らない。

task_013: prompt caching とコスト計測。
- system をブロック形式にして cache_control を付与し、content_blocks 中の
  最後の image ブロックにも cache_control を付与する（プレフィックスキャッシュ）。
  content_blocks は image → text の順序を維持するよう並び替えを保証する
  （安定ブロックである画像を先頭側、可変なテキストを後ろ側に置くことで
  プレフィックス一致によるキャッシュヒットを狙う）。
- モジュールレベルの UsageTotals に全呼び出しの usage を加算し、
  get_usage_totals() / reset_usage_totals() で参照・リセットできるようにする
  （runner への配線は後続タスク。ここでは集計APIの公開のみ）。
- estimate_cost_usd() で opus-4-8 の料金レート（モジュール先頭の定数）から
  概算コストを算出する。
"""
import base64
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional

import anthropic
from anthropic import AsyncAnthropic
from PIL import Image

from app.config import settings

from .base_image_generator import (
    SYSTEM_PROMPT,
    BaseImageGenerator,
    ImageGenerationError,
    TileRequiredError,
    render_css_from_screenshot_prompt,
    render_fix_code_prompt,
    render_generate_prompt,
    render_js_from_video_prompt,
)
from .schemas import GenerationResult, json_schema_for

if TYPE_CHECKING:
    from .page_spec import PageSpec

# Prepended to the prompt when a single page is split into vertical tiles so the
# model treats the ordered image blocks as one continuous page.
_TILE_NOTICE = (
    "以下の画像は1ページを上から順に分割したタイルです（隣接タイルには重複帯があります）。"
    "全タイルを合わせて1ページとして扱い、重複部分を二重に再現しないでください。\n\n"
)

logger = logging.getLogger(__name__)

# Instruction appended to the prompt on a max_tokens retry to keep the output shorter.
_CONCISE_RETRY_HINT = (
    "\n\n【重要】前回の出力はトークン上限に達して途中で切れました。"
    "出力コードは冗長なコメントを避け、簡潔にまとめてください（機能は維持）。"
)

# ============================================================================
# task_013: prompt caching コスト定数（claude-opus-4-8）
# ============================================================================
# 出典: claude-api スキル SKILL.md の Current Models 表（opus-4-8 の base 料金）と
# shared/prompt-caching.md の cache_read/cache_creation 係数。
# 1M トークンあたりの USD 単価。
OPUS_4_8_INPUT_PRICE_PER_MTOK: float = 5.00
OPUS_4_8_OUTPUT_PRICE_PER_MTOK: float = 25.00
# cache_read は input の 0.1 倍、cache_creation（5分TTL既定）は input の 1.25 倍。
CACHE_READ_MULTIPLIER: float = 0.1
CACHE_CREATION_MULTIPLIER: float = 1.25


@dataclass
class UsageTotals:
    """全 Claude 呼び出しの累積 usage。

    input_tokens / output_tokens はキャッシュ非対象分（response.usage の
    input_tokens / output_tokens をそのまま加算）。cache_creation_input_tokens /
    cache_read_input_tokens は同名フィールドをそのまま加算する。
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    call_count: int = 0

    def add(self, usage) -> None:
        """response.usage オブジェクトから各フィールドを加算する。

        usage が None、または個々のフィールドが無い（旧形式レスポンス・
        cache 未対応のモック等）場合は getattr(..., 0) で 0 として扱い、
        例外を送出しない。
        """
        if usage is None:
            self.call_count += 1
            return
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_creation_input_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        self.cache_read_input_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.call_count += 1


# モジュールレベルの累積 usage。全 ClaudeImageGenerator インスタンス・全呼び出し
# 経路（生成・分析・リファインメント）で共有する単一のカウンタ。
_usage_totals = UsageTotals()


def get_usage_totals() -> UsageTotals:
    """モジュールレベルの累積 usage を返す（コピーではなく参照）。"""
    return _usage_totals


def reset_usage_totals() -> None:
    """モジュールレベルの累積 usage をゼロにリセットする。"""
    global _usage_totals
    _usage_totals = UsageTotals()


def estimate_cost_usd(totals: UsageTotals) -> float:
    """UsageTotals から claude-opus-4-8 の概算コスト（USD）を算出する。

    - input_tokens: OPUS_4_8_INPUT_PRICE_PER_MTOK でフルレート課金
    - output_tokens: OPUS_4_8_OUTPUT_PRICE_PER_MTOK でフルレート課金
    - cache_read_input_tokens: input レートの CACHE_READ_MULTIPLIER 倍
    - cache_creation_input_tokens: input レートの CACHE_CREATION_MULTIPLIER 倍
    """
    input_cost = totals.input_tokens / 1_000_000 * OPUS_4_8_INPUT_PRICE_PER_MTOK
    output_cost = totals.output_tokens / 1_000_000 * OPUS_4_8_OUTPUT_PRICE_PER_MTOK
    cache_read_cost = (
        totals.cache_read_input_tokens
        / 1_000_000
        * OPUS_4_8_INPUT_PRICE_PER_MTOK
        * CACHE_READ_MULTIPLIER
    )
    cache_creation_cost = (
        totals.cache_creation_input_tokens
        / 1_000_000
        * OPUS_4_8_INPUT_PRICE_PER_MTOK
        * CACHE_CREATION_MULTIPLIER
    )
    return input_cost + output_cost + cache_read_cost + cache_creation_cost


class ClaudeImageGenerator(BaseImageGenerator):
    """Claude（Anthropic）を使用した画像ベースジェネレーター"""

    def __init__(self, model: Optional[str] = None, timeout: int = 900):
        """
        Args:
            model: 使用するClaudeモデル（未指定時は settings.GENERATOR_MODEL_ID）
            timeout: APIタイムアウト（秒、デフォルト900=15分）
        """
        import httpx
        self.model = model or settings.GENERATOR_MODEL_ID
        self.timeout = timeout

        # APIキーを明示的に設定
        api_key = settings.ANTHROPIC_API_KEY
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is not set in environment or config")

        http_timeout = httpx.Timeout(timeout, read=timeout, write=10.0, connect=5.0)
        # 同期クライアント（既存の互換用途・他モジュールが .client を参照するため保持）
        self.client = anthropic.Anthropic(api_key=api_key, timeout=http_timeout)
        # 生成本体は非同期ストリーミングで呼び出す
        self.async_client = AsyncAnthropic(api_key=api_key, timeout=http_timeout)

    def get_model_name(self) -> str:
        """使用しているモデル名を返す"""
        return f"Claude ({self.model})"

    # ========================================
    # 共通 API ヘルパー（ストリーミング + structured outputs）
    # ========================================

    async def _call_structured(
        self,
        *,
        system: Optional[str],
        content_blocks: List[dict],
        schema: dict,
        max_tokens: Optional[int] = None,
    ) -> Dict[str, str]:
        """
        AsyncAnthropic + streaming + output_config(json_schema) で1回の生成を行う。

        - stop_reason == "max_tokens": 1回だけ簡潔化ヒントを付けて再試行。
          再試行も切れたら ImageGenerationError を raise（呼び出し側でセクション失敗
          として扱われる既存機構に乗せる）。
        - stop_reason == "refusal": ImageGenerationError で明示メッセージ。
        - usage（input/output tokens）を logger.info で記録。

        Args:
            system: システムプロンプト（None なら送らない）
            content_blocks: user メッセージの content ブロックリスト
            schema: structured outputs 用の JSON schema（全 object に
                    additionalProperties:false と required が必要）
            max_tokens: 最大出力トークン（未指定時は settings.GENERATION_MAX_TOKENS）

        Returns:
            スキーマ準拠の JSON をパースした dict

        Raises:
            ImageGenerationError: 尻切れ再試行失敗・拒否・API エラー時
        """
        effective_max_tokens = max_tokens or settings.GENERATION_MAX_TOKENS

        # 再試行時に末尾の text ブロックへヒントを追記するための現在ブロック
        blocks = content_blocks

        for attempt in range(2):  # 初回 + max_tokens 再試行1回
            message = await self._stream_once(
                system=system,
                content_blocks=blocks,
                schema=schema,
                max_tokens=effective_max_tokens,
            )

            stop_reason = message.stop_reason

            if stop_reason == "refusal":
                details = getattr(message, "stop_details", None)
                logger.error(f"Claude refused the request (stop_details={details})")
                raise ImageGenerationError(
                    f"Claude refused to generate (safety refusal): {details}"
                )

            if stop_reason == "max_tokens":
                logger.warning(
                    f"Claude hit max_tokens (attempt {attempt + 1}/2, "
                    f"max_tokens={effective_max_tokens})"
                )
                if attempt == 0:
                    # 末尾に簡潔化ヒントを付けて再試行
                    blocks = self._append_hint(content_blocks, _CONCISE_RETRY_HINT)
                    continue
                raise ImageGenerationError(
                    "Claude output was truncated (max_tokens) even after a concise retry"
                )

            # 正常完了（end_turn 等）
            return self._parse_structured_message(message)

        # ループを抜けることはないが保険
        raise ImageGenerationError("Claude generation failed (unexpected loop exit)")

    async def _stream_once(
        self,
        *,
        system: Optional[str],
        content_blocks: List[dict],
        schema: dict,
        max_tokens: int,
    ):
        """1回のストリーミング呼び出しを行い、最終 Message を返す。

        task_013: prompt caching のためリクエスト構築時に以下を行う。
        - system をブロック形式（[{"type": "text", "text": ..., "cache_control": ...}]）
          にして cache_control を付与する。
        - content_blocks が image → text の順序でない場合（例: タイル通知テキストが
          先頭のケース）、安定ブロック（画像）を先頭側・可変ブロック（テキスト）を
          後ろ側に並べ替えてからコピーを送信する（プレフィックス一致でのキャッシュ
          ヒットを最大化するため）。元の image/text 相対順序はそれぞれ維持する。
        - 並べ替え後の content_blocks 中、最後の image ブロックに cache_control を
          付与する（4096トークン未満のプレフィックスは黙ってキャッシュされない仕様
          だが、明示的エラーにはならないためここでは常に付与する）。
        """
        ordered_blocks = self._blocks_with_cache_control(content_blocks)

        kwargs: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": ordered_blocks}],
            # output_config は SDK の型に無いため extra_body 経由で送る（API 側で
            # 応答テキストがスキーマ準拠 JSON であることを保証する）。
            "extra_body": {
                "output_config": {
                    "format": {"type": "json_schema", "schema": schema}
                }
            },
        }
        if system:
            kwargs["system"] = [
                {
                    "type": "text",
                    "text": system,
                    "cache_control": {"type": "ephemeral"},
                }
            ]

        try:
            async with self.async_client.messages.stream(**kwargs) as stream:
                message = await stream.get_final_message()
        except anthropic.APIError as e:
            logger.error(f"Claude API error: {e}")
            raise ImageGenerationError(f"Claude API error: {e}")

        usage = getattr(message, "usage", None)
        _usage_totals.add(usage)
        if usage is not None:
            logger.info(
                "Claude usage: input_tokens=%s output_tokens=%s "
                "cache_creation_input_tokens=%s cache_read_input_tokens=%s (stop_reason=%s)",
                getattr(usage, "input_tokens", "?"),
                getattr(usage, "output_tokens", "?"),
                getattr(usage, "cache_creation_input_tokens", "?"),
                getattr(usage, "cache_read_input_tokens", "?"),
                message.stop_reason,
            )
        return message

    async def _call_tool(
        self,
        *,
        system: Optional[str],
        content_blocks: List[dict],
        tool: dict,
        max_tokens: Optional[int] = None,
    ) -> dict:
        """
        strict tool use で1回のツール呼び出しを行い、tool_use ブロックの input を返す。

        `_stream_once` と同じ prompt caching 規約（system をブロック化して
        cache_control を付与、content_blocks は image → text の順へ並べ替え、
        最後の image ブロックに cache_control を付与）を使う。tool_choice は
        当該ツールを強制（{"type": "tool", "name": tool["name"]}）する。

        Args:
            system: システムプロンプト（None なら送らない）
            content_blocks: user メッセージの content ブロックリスト
            tool: strict tool use のツール定義（strict:true, additionalProperties:false 前提）
            max_tokens: 最大出力トークン（未指定時は settings.GENERATION_MAX_TOKENS）

        Returns:
            tool_use.input（dict）。ツール未使用・不正応答時は ImageGenerationError。

        Raises:
            ImageGenerationError: 拒否・API エラー・tool_use ブロック不在時
        """
        effective_max_tokens = max_tokens or settings.GENERATION_MAX_TOKENS
        ordered_blocks = self._blocks_with_cache_control(content_blocks)

        kwargs: dict = {
            "model": self.model,
            "max_tokens": effective_max_tokens,
            "messages": [{"role": "user", "content": ordered_blocks}],
            "tools": [tool],
            "tool_choice": {"type": "tool", "name": tool["name"]},
        }
        if system:
            kwargs["system"] = [
                {
                    "type": "text",
                    "text": system,
                    "cache_control": {"type": "ephemeral"},
                }
            ]

        try:
            async with self.async_client.messages.stream(**kwargs) as stream:
                message = await stream.get_final_message()
        except anthropic.APIError as e:
            logger.error(f"Claude tool-use API error: {e}")
            raise ImageGenerationError(f"Claude tool-use API error: {e}")

        usage = getattr(message, "usage", None)
        _usage_totals.add(usage)
        if usage is not None:
            logger.info(
                "Claude tool-use usage: input_tokens=%s output_tokens=%s "
                "cache_creation_input_tokens=%s cache_read_input_tokens=%s (stop_reason=%s)",
                getattr(usage, "input_tokens", "?"),
                getattr(usage, "output_tokens", "?"),
                getattr(usage, "cache_creation_input_tokens", "?"),
                getattr(usage, "cache_read_input_tokens", "?"),
                message.stop_reason,
            )

        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            raise ImageGenerationError(
                f"Claude refused the tool-use request (stop_details={details})"
            )

        for block in message.content:
            if getattr(block, "type", None) == "tool_use":
                tool_input = getattr(block, "input", None)
                if isinstance(tool_input, dict):
                    return tool_input
                raise ImageGenerationError(
                    f"Claude tool_use input was not an object: {type(tool_input)!r}"
                )

        raise ImageGenerationError(
            f"Claude returned no tool_use block (stop_reason={message.stop_reason})"
        )

    @staticmethod
    def _blocks_with_cache_control(content_blocks: List[dict]) -> List[dict]:
        """content_blocks を image 先頭・text 後続の順に正し、最後の image
        ブロックへ cache_control を付与したコピーを返す（元のリストは変更しない）。

        image / text 以外の種別（video 等）は元の相対位置を保った上で、
        image ブロック群の直後に挿入する（image → 付随種別 → text という
        安定ブロック優先の並びを保つため）。
        """
        images = [dict(b) for b in content_blocks if b.get("type") == "image"]
        texts = [dict(b) for b in content_blocks if b.get("type") == "text"]
        others = [dict(b) for b in content_blocks if b.get("type") not in ("image", "text")]

        if images:
            images[-1]["cache_control"] = {"type": "ephemeral"}

        return images + others + texts

    def _parse_structured_message(self, message) -> Dict[str, str]:
        """
        structured outputs の応答から text を取り出し、GenerationResult 検証して返す。

        output_config.format 指定時、応答の最初の text ブロックはスキーマ準拠 JSON。
        """
        import json

        text = None
        for block in message.content:
            if getattr(block, "type", None) == "text":
                text = getattr(block, "text", None)
                break

        if not text:
            raise ImageGenerationError(
                f"Empty structured response from Claude (stop_reason={message.stop_reason})"
            )

        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ImageGenerationError(
                f"Structured response was not valid JSON: {e}\nPreview: {text[:300]}"
            )

        result = GenerationResult.model_validate(data)
        logger.info("Structured response parsed successfully")
        return {"html": result.html, "css": result.css, "js": result.js}

    @staticmethod
    def _append_hint(content_blocks: List[dict], hint: str) -> List[dict]:
        """content ブロック末尾の text にヒントを追記した新しいリストを返す。"""
        new_blocks = [dict(b) for b in content_blocks]
        for block in reversed(new_blocks):
            if block.get("type") == "text":
                block["text"] = block.get("text", "") + hint
                return new_blocks
        # text ブロックが無ければ追加
        new_blocks.append({"type": "text", "text": hint.strip()})
        return new_blocks

    @staticmethod
    def _image_block(image_data: str, media_type: str) -> dict:
        """base64 画像の content ブロックを構築。"""
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": image_data,
            },
        }

    @staticmethod
    def _video_block(video_data: str, media_type: str) -> dict:
        """base64 動画の content ブロックを構築。"""
        return {
            "type": "video",
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": video_data,
            },
        }

    async def generate_from_image(
        self,
        image_path: str,
        html_content: Optional[str] = None,
        video_path: Optional[str] = None,
        viewport_width: int = 1366,
        viewport_height: int = 768,
        design_tokens: Optional[Dict] = None,
        page_spec: Optional["PageSpec"] = None,
        assets_block: str = "",
    ) -> Dict[str, str]:
        """
        スクリーンショット画像からHTML/CSS/JSを生成

        Args:
            image_path: スクリーンショット画像のパス
            html_content: オリジナルHTMLソース（オプション）
            video_path: 録画ビデオパス（オプション）
            viewport_width: ビューポート幅
            viewport_height: ビューポート高さ
            design_tokens: デザイン要素タプル (colors, fonts)
            page_spec: task_007 の PageSpec（GTありの場合のみ）。非Noneの場合、
                生成プロンプトに page_spec.to_prompt_block() が注入される。
            assets_block: task_008 の assets.build_assets_manifest_block() 出力。
                非空の場合、生成プロンプトに実アセット参照の指示が注入される。

        Returns:
            {"html": "...", "css": "...", "js": "..."}

        Raises:
            ImageGenerationError: 生成失敗時
        """
        # 画像を前処理（クロップは廃止済み）
        img, _ = self._prepare_image(image_path)

        # HTMLコンテキストの準備
        if html_content:
            html_context = html_content
            logger.info(f"Using HTML context: {len(html_content)} chars")
        else:
            html_context = "（提供なし）"

        # デザイン要素の準備
        if design_tokens:
            design_colors = ", ".join(design_tokens.get("colors", []))
            design_fonts = ", ".join(design_tokens.get("fonts", []))
            logger.info(f"Using design tokens - Colors: {len(design_tokens.get('colors', []))}, Fonts: {len(design_tokens.get('fonts', []))}")
        else:
            design_colors = "（画像から推測してください）"
            design_fonts = "（画像から推測してください）"

        page_spec_block = page_spec.to_prompt_block() if page_spec else ""
        if page_spec:
            logger.info(f"Using PageSpec: {len(page_spec.text_inventory)} text items")
        if assets_block:
            logger.info("Using assets_block (task_008 real assets)")

        # プロンプト生成（Jinja2テンプレートから）
        prompt = render_generate_prompt(
            viewport_width=viewport_width,
            html_context=html_context,
            design_colors=design_colors,
            design_fonts=design_fonts,
            page_spec_block=page_spec_block,
            assets_block=assets_block,
        )

        # Base64エンコード（品質下限を守る。収まらなければ TileRequiredError）
        try:
            image_data, media_type = self._encode_image_to_base64(img)
        except TileRequiredError as e:
            # 品質を落とさずにタイル分割へフォールバック（複数 image ブロック）。
            # 巨大ページのため動画は付けず、タイル化した静止画で生成する。
            logger.info(f"Falling back to tiled encoding: {e}")
            return await self._call_api_with_tiles(img, prompt)

        # 動画がある場合は動画付きで呼び出し
        if video_path and Path(video_path).exists():
            logger.info(f"Using video input: {video_path}")
            video_data, video_media_type = self._encode_video_to_base64(video_path)
            if video_data:
                return await self._call_api_with_image_and_video(
                    image_data, media_type, video_data, video_media_type, prompt
                )
            else:
                logger.warning("Failed to encode video, falling back to image-only")

        return await self._call_api_with_image(image_data, media_type, prompt)

    async def _call_api_with_tiles(
        self,
        img: Image.Image,
        prompt: str,
        use_system_prompt: bool = True,
    ) -> Dict[str, str]:
        """
        画像を縦タイルに分割し、複数 image ブロック＋タイル説明テキストで生成する。

        タイルは上から順に並べ、先頭にタイルであることを説明するテキストブロックを
        置く。全タイルを合わせて1ページとして扱わせる。

        Raises:
            ImageGenerationError: タイル数上限超過・生成失敗時
        """
        tiles = self.encode_image_as_tiles(img)
        logger.info(f"Generating from {len(tiles)} tiles")

        content_blocks: List[dict] = [
            {"type": "text", "text": _TILE_NOTICE + prompt},
        ]
        for tile in tiles:
            content_blocks.append(self._image_block(tile["data"], tile["media_type"]))

        return await self._call_structured(
            system=SYSTEM_PROMPT if use_system_prompt else None,
            content_blocks=content_blocks,
            schema=json_schema_for(GenerationResult),
        )

    async def fix_code(
        self,
        current_code: Dict[str, str],
        diff_report: str,
        image_path: Optional[str] = None
    ) -> Dict[str, str]:
        """
        コードを修正

        Args:
            current_code: 現在のコード
            diff_report: 差分レポート
            image_path: オリジナル画像パス（参照用）

        Returns:
            修正後のコード
        """
        logger.info("Fixing code based on verification report...")

        # プロンプト作成
        prompt = render_fix_code_prompt(diff_report=diff_report)

        # 現在のコードを追加
        prompt += "\n\n## 現在のコード\n"
        prompt += f"### HTML\n```html\n{current_code.get('html', '')}\n```\n\n"
        prompt += f"### CSS\n```css\n{current_code.get('css', '')}\n```\n\n"
        if current_code.get('js'):
            prompt += f"### JavaScript\n```javascript\n{current_code.get('js', '')}\n```\n\n"

        # 画像がある場合は画像付きで呼び出し
        if image_path:
            img, _ = self._prepare_image(image_path)
            image_data, media_type = self._encode_image_to_base64(img)
            return await self._call_api_with_image(image_data, media_type, prompt)
        else:
            # 画像なしでテキストのみで呼び出し
            return await self._call_api_text_only(prompt)

    async def _call_api_text_only(self, prompt: str) -> Dict[str, str]:
        """テキストのみでAPIを呼び出し"""
        return await self._call_structured(
            system=SYSTEM_PROMPT,
            content_blocks=[{"type": "text", "text": prompt}],
            schema=json_schema_for(GenerationResult),
        )

    async def _call_api_with_image(
        self,
        image_data: str,
        media_type: str,
        prompt: str,
        use_system_prompt: bool = True
    ) -> Dict[str, str]:
        """画像付きでAPIを呼び出し"""
        return await self._call_structured(
            system=SYSTEM_PROMPT if use_system_prompt else None,
            content_blocks=[
                self._image_block(image_data, media_type),
                {"type": "text", "text": prompt},
            ],
            schema=json_schema_for(GenerationResult),
        )

    def _encode_video_to_base64(self, video_path: str) -> tuple[Optional[str], str]:
        """
        動画をBase64エンコード

        Args:
            video_path: 動画ファイルパス

        Returns:
            (base64データ, メディアタイプ) または (None, "") エラー時
        """
        try:
            video_file = Path(video_path)
            if not video_file.exists():
                logger.error(f"Video file not found: {video_path}")
                return None, ""

            # ファイルサイズチェック（Claudeの制限は約25MB）
            file_size = video_file.stat().st_size
            max_size = 25 * 1024 * 1024  # 25MB
            if file_size > max_size:
                logger.warning(f"Video file too large ({file_size / 1024 / 1024:.1f}MB > 25MB), skipping video input")
                return None, ""

            # 拡張子からメディアタイプを判定
            extension = video_file.suffix.lower()
            media_type_map = {
                ".webm": "video/webm",
                ".mp4": "video/mp4",
                ".mov": "video/quicktime",
                ".avi": "video/x-msvideo",
            }
            media_type = media_type_map.get(extension, "video/webm")

            # Base64エンコード
            with open(video_path, "rb") as f:
                video_data = base64.b64encode(f.read()).decode("utf-8")

            logger.info(f"Video encoded: {file_size / 1024 / 1024:.1f}MB, type={media_type}")
            return video_data, media_type

        except Exception as e:
            logger.error(f"Failed to encode video: {e}")
            return None, ""

    async def _call_api_with_image_and_video(
        self,
        image_data: str,
        image_media_type: str,
        video_data: str,
        video_media_type: str,
        prompt: str,
        use_system_prompt: bool = True
    ) -> Dict[str, str]:
        """画像と動画付きでAPIを呼び出し"""
        logger.info("Calling Claude API with image and video...")

        # 動画用の追加プロンプト
        video_prompt = """
## 追加リソース: 録画動画
添付の動画はWebページをスクロールしながら録画したものです。
動画から以下の情報を抽出して活用してください：
- スクロール中に表示される全セクションの詳細
- アニメーションやホバー効果
- 実際の画像の見た目
- コンテンツの配置と流れ

動画とスクリーンショットの両方を参考にして、より正確なHTML/CSS/JSを生成してください。
"""
        full_prompt = video_prompt + "\n\n" + prompt

        try:
            return await self._call_structured(
                system=SYSTEM_PROMPT if use_system_prompt else None,
                content_blocks=[
                    self._video_block(video_data, video_media_type),
                    self._image_block(image_data, image_media_type),
                    {"type": "text", "text": full_prompt},
                ],
                schema=json_schema_for(GenerationResult),
            )
        except ImageGenerationError as e:
            logger.error(f"Claude API error with video: {e}")
            # 動画付きで失敗した場合、画像のみで再試行
            logger.info("Retrying with image only...")
            return await self._call_api_with_image(image_data, image_media_type, prompt, use_system_prompt)

    # ========================================
    # 3段階生成メソッド（HTML → CSS → JS）
    # ========================================

    async def generate_three_step(
        self,
        image_path: str,
        html_content: str,
        video_path: Optional[str] = None,
        design_tokens: Optional[Dict] = None
    ) -> Dict[str, str]:
        """
        3段階生成: HTML → CSS → JS (旧バージョン)
        """
        return await self.generate_three_step_v2(image_path, html_content, video_path, design_tokens)

    async def generate_three_step_v2(
        self,
        image_path: str,
        html_content: str,
        video_path: Optional[str] = None,
        design_tokens: Optional[Dict] = None
    ) -> Dict[str, str]:
        """
        3段階生成 v2: HTML → CSS → JS（分割なし、シンプル版）

        HTMLを分割せず、各ステップで1種類のみ生成してトークン制限を回避。

        Args:
            image_path: スクリーンショット画像パス
            html_content: 元のHTMLソース
            video_path: 録画動画パス（オプション）
            design_tokens: デザイン要素

        Returns:
            {"html": "...", "css": "...", "js": "..."}
        """
        logger.info("Starting 3-step v2 generation (simple, no splitting)")

        # Step 1: HTMLクリーンアップ（ローカル処理）
        logger.info("Step 1: Cleaning up HTML (local processing)...")
        clean_html = self._step1_cleanup_html(html_content)
        logger.info(f"Step 1 complete: HTML length = {len(clean_html)}")

        # Step 2: スクリーンショットからCSS生成（HTML全体を参照）
        logger.info("Step 2: Generating CSS from screenshot...")
        css = await self._step2_generate_css_v2(image_path, clean_html, design_tokens)
        logger.info(f"Step 2 complete: CSS length = {len(css)}")

        # Step 3: 動画からJS生成
        logger.info("Step 3: Generating JS from video...")
        js = await self._step3_generate_js_v2(video_path, clean_html, css)
        logger.info(f"Step 3 complete: JS length = {len(js)}")

        return {
            "html": clean_html,
            "css": css,
            "js": js
        }

    def _split_html_into_parts(self, html_content: str, num_parts: int = 3) -> list:
        """HTMLを指定数のパートに分割"""
        import re

        # bodyタグの中身を抽出
        body_match = re.search(r'<body[^>]*>(.*?)</body>', html_content, re.DOTALL | re.IGNORECASE)
        if not body_match:
            # bodyがない場合はそのまま分割
            total_len = len(html_content)
            part_size = total_len // num_parts
            parts = []
            for i in range(num_parts):
                start = i * part_size
                end = (i + 1) * part_size if i < num_parts - 1 else total_len
                parts.append(html_content[start:end])
            return parts

        body_content = body_match.group(1)
        head_match = re.search(r'<head[^>]*>.*?</head>', html_content, re.DOTALL | re.IGNORECASE)
        head_content = head_match.group(0) if head_match else ""

        # 主要なセクションタグで分割を試みる
        section_tags = ['section', 'article', 'main', 'header', 'footer', 'nav', 'div']
        sections = []

        for tag in section_tags:
            pattern = rf'<{tag}[^>]*>.*?</{tag}>'
            found_sections = re.findall(pattern, body_content, re.DOTALL | re.IGNORECASE)
            if len(found_sections) >= num_parts:
                sections = found_sections
                break

        if len(sections) >= num_parts:
            # セクションをグループ化
            sections_per_part = len(sections) // num_parts
            parts = []
            for i in range(num_parts):
                start_idx = i * sections_per_part
                end_idx = (i + 1) * sections_per_part if i < num_parts - 1 else len(sections)
                part_sections = sections[start_idx:end_idx]
                part_html = f"<!DOCTYPE html><html><head>{head_content}</head><body>{''.join(part_sections)}</body></html>"
                parts.append(part_html)
            return parts
        else:
            # セクションが見つからない場合は文字数で分割
            total_len = len(body_content)
            part_size = total_len // num_parts
            parts = []
            for i in range(num_parts):
                start = i * part_size
                end = (i + 1) * part_size if i < num_parts - 1 else total_len
                part_body = body_content[start:end]
                part_html = f"<!DOCTYPE html><html>{head_content}<body>{part_body}</body></html>"
                parts.append(part_html)
            return parts

    def _combine_css_parts(self, css_parts: list) -> str:
        """複数のCSSパートを結合（重複除去）"""
        import re

        combined = "/* Combined CSS from multiple parts */\n\n"
        seen_selectors = set()

        for i, css in enumerate(css_parts):
            combined += f"/* === Part {i+1} === */\n"

            # CSSルールを抽出
            rules = re.findall(r'([^{]+)\{([^}]+)\}', css)
            for selector, properties in rules:
                selector = selector.strip()
                if selector and selector not in seen_selectors:
                    seen_selectors.add(selector)
                    combined += f"{selector} {{\n{properties}\n}}\n\n"

        return combined

    def _step1_cleanup_html(self, html_content: str) -> str:
        """Step 1: HTMLクリーンアップ（ローカル処理、AIは使わない）

        インラインスタイル、スクリプト、不要な属性を削除して
        外部CSS/JSで制御できる状態にする。
        """
        import re

        html = html_content

        # <style>タグを削除（外部CSSで置き換えるため）
        html = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.DOTALL | re.IGNORECASE)

        # <script>タグを削除（外部JSで置き換えるため）
        html = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE)

        # style属性を削除
        html = re.sub(r'\s+style\s*=\s*["\'][^"\']*["\']', '', html, flags=re.IGNORECASE)

        # onclick等のイベントハンドラを削除
        html = re.sub(r'\s+on\w+\s*=\s*["\'][^"\']*["\']', '', html, flags=re.IGNORECASE)

        # 外部CSS/JSリンクを追加（headの終わりに）
        if '</head>' in html.lower():
            css_link = '<link rel="stylesheet" href="styles.css">'
            js_link = '<script src="script.js" defer></script>'
            html = re.sub(
                r'(</head>)',
                f'{css_link}\n{js_link}\n\\1',
                html,
                flags=re.IGNORECASE
            )

        logger.info(f"HTML cleaned: {len(html_content)} -> {len(html)} chars")
        return html

    def _extract_html_summary(self, html_content: str, max_chars: int = 8000) -> str:
        """HTMLを要約して重要な部分だけ抽出"""
        import re

        # クラス名とID名を抽出
        classes = set(re.findall(r'class=["\']([^"\']+)["\']', html_content))
        ids = set(re.findall(r'id=["\']([^"\']+)["\']', html_content))

        # HTMLが短ければそのまま返す
        if len(html_content) <= max_chars:
            return html_content

        # 長い場合は先頭と末尾を結合
        head_part = html_content[:max_chars // 2]
        tail_part = html_content[-(max_chars // 2):]

        summary = f"{head_part}\n\n<!-- ... 省略 ({len(html_content)} chars total) ... -->\n\n{tail_part}"
        summary += f"\n\n<!-- 使用クラス: {', '.join(list(classes)[:50])} -->"
        summary += f"\n<!-- 使用ID: {', '.join(list(ids)[:30])} -->"

        return summary

    async def _step2_generate_css(
        self,
        image_path: str,
        html_content: str,
        design_tokens: Optional[Dict] = None
    ) -> str:
        """Step 2: スクリーンショットからCSS生成"""
        # 画像を準備
        img, _ = self._prepare_image(image_path)
        image_data, media_type = self._encode_image_to_base64(img)

        # デザイン要素
        if design_tokens:
            design_colors = ", ".join(design_tokens.get("colors", []))
            design_fonts = ", ".join(design_tokens.get("fonts", []))
        else:
            design_colors = "（画像から推測してください）"
            design_fonts = "（画像から推測してください）"

        # HTMLを要約（トークン制限対策）
        html_summary = self._extract_html_summary(html_content)
        logger.info(f"HTML summary for CSS: {len(html_content)} -> {len(html_summary)} chars")

        prompt = render_css_from_screenshot_prompt(
            html_content=html_summary,
            design_colors=design_colors,
            design_fonts=design_fonts,
        )

        try:
            result = await self._call_structured(
                system="あなたはCSSの専門家です。スクリーンショットを見て正確なCSSを生成します。",
                content_blocks=[
                    self._image_block(image_data, media_type),
                    {"type": "text", "text": prompt},
                ],
                schema=json_schema_for(GenerationResult),
            )
            return result.get("css", "/* No CSS generated */")
        except Exception as e:
            logger.error(f"Step 2 failed: {e}")
            return "/* CSS generation failed */"

    async def _step3_generate_js(
        self,
        video_path: Optional[str],
        html_content: str,
        css_content: str
    ) -> str:
        """Step 3: 動画からJS生成"""
        # HTMLとCSSを要約（トークン制限対策）
        html_summary = self._extract_html_summary(html_content, max_chars=4000)
        css_summary = css_content[:4000] if len(css_content) > 4000 else css_content

        logger.info(f"HTML summary for JS: {len(html_content)} -> {len(html_summary)} chars")
        logger.info(f"CSS summary for JS: {len(css_content)} -> {len(css_summary)} chars")

        prompt = render_js_from_video_prompt(
            html_content=html_summary,
            css_content=css_summary,
        )

        # 動画がある場合
        if video_path and Path(video_path).exists():
            video_data, video_media_type = self._encode_video_to_base64(video_path)
            if video_data:
                try:
                    result = await self._call_structured(
                        system="あなたはJavaScriptの専門家です。動画を分析してアニメーションやインタラクションを実装します。",
                        content_blocks=[
                            self._video_block(video_data, video_media_type),
                            {"type": "text", "text": prompt},
                        ],
                        schema=json_schema_for(GenerationResult),
                    )
                    return result.get("js", "// No JS generated")
                except Exception as e:
                    logger.error(f"Step 3 with video failed: {e}")

        # 動画がない場合は最小限のJSを返す
        logger.info("No video available, returning minimal JS")
        return self._generate_minimal_js()

    def _generate_minimal_js(self) -> str:
        """最小限のJSを返す"""
        return """// Minimal initialization
document.addEventListener('DOMContentLoaded', function() {
    console.log('Page loaded');
});
"""

    # ========================================
    # v2メソッド（.format()を使わない）
    # ========================================

    async def _step2_generate_css_v2(
        self,
        image_path: str,
        html_content: str,
        design_tokens: Optional[Dict] = None
    ) -> str:
        """Step 2 v2: スクリーンショットからCSS生成（.format()不使用）"""
        # 画像を準備
        img, _ = self._prepare_image(image_path)
        image_data, media_type = self._encode_image_to_base64(img)

        # デザイン要素
        if design_tokens:
            design_colors = ", ".join(design_tokens.get("colors", []))
            design_fonts = ", ".join(design_tokens.get("fonts", []))
        else:
            design_colors = "（画像から推測してください）"
            design_fonts = "（画像から推測してください）"

        # HTMLを要約（長すぎる場合）
        if len(html_content) > 8000:
            html_summary = html_content[:4000] + "\n\n<!-- ... 省略 ... -->\n\n" + html_content[-4000:]
        else:
            html_summary = html_content

        # プロンプトを直接構築（.format()不使用）
        prompt = f"""添付のスクリーンショット画像を参照して、以下のHTMLに対応するCSSを生成してください。

## 参照HTML
```html
{html_summary}
```

## デザイン要素
- 抽出された色: {design_colors}
- 抽出されたフォント: {design_fonts}

## CSS生成要件
1. スクリーンショットの見た目を忠実に再現
2. 色は正確なHEX値またはRGB値を使用
3. フォントファミリー、サイズ、太さ、行間を正確に
4. Flexbox/CSS Gridで正確な配置
5. margin/paddingを正確に
6. 背景色、グラデーション、パターンを再現
7. ボーダー、角丸を正確に
8. メディアクエリで768px以下のスマホ対応

## 出力
指定スキーマ (html/css/js) に従って出力してください。cssにCSS本体を入れ、
html/jsは空文字列で構いません。"""

        try:
            result = await self._call_structured(
                system="あなたはCSSの専門家です。スクリーンショットを見て正確なCSSを生成します。CSSのみを出力してください。",
                content_blocks=[
                    self._image_block(image_data, media_type),
                    {"type": "text", "text": prompt},
                ],
                schema=json_schema_for(GenerationResult),
            )
            return result.get("css", "/* No CSS generated */")
        except Exception as e:
            logger.error(f"Step 2 v2 failed: {e}")
            return "/* CSS generation failed */"

    async def _step3_generate_js_v2(
        self,
        video_path: Optional[str],
        html_content: str,
        css_content: str
    ) -> str:
        """Step 3 v2: 動画からJS生成（.format()不使用）"""
        # HTMLとCSSを要約
        if len(html_content) > 4000:
            html_summary = html_content[:2000] + "\n<!-- ... 省略 ... -->\n" + html_content[-2000:]
        else:
            html_summary = html_content

        if len(css_content) > 4000:
            css_summary = css_content[:2000] + "\n/* ... 省略 ... */\n" + css_content[-2000:]
        else:
            css_summary = css_content

        # プロンプトを直接構築
        prompt = f"""添付の動画は、Webページをスクロールしながら録画したものです。
動画を分析して、以下のHTMLに対応するJavaScriptを生成してください。

## 参照HTML
```html
{html_summary}
```

## 参照CSS
```css
{css_summary}
```

## 動画から抽出すべき情報
1. スクロールアニメーション（フェードイン、スライドイン等）
2. ホバーエフェクト
3. ナビゲーション（ハンバーガーメニュー、スムーススクロール）
4. スライダー/カルーセル
5. モーダル/ポップアップ
6. その他インタラクション

## JS生成要件
1. バニラJS（外部ライブラリ不使用）
2. DOMContentLoadedで初期化
3. IntersectionObserverを適切に使用
4. キーボード操作も考慮

## 出力
指定スキーマ (html/css/js) に従って出力してください。jsにJavaScript本体を入れ、
html/cssは空文字列で構いません。"""

        # 動画がある場合
        if video_path and Path(video_path).exists():
            video_data, video_media_type = self._encode_video_to_base64(video_path)
            if video_data:
                try:
                    result = await self._call_structured(
                        system="あなたはJavaScriptの専門家です。動画を分析してアニメーションやインタラクションを実装します。JSのみを出力してください。",
                        content_blocks=[
                            self._video_block(video_data, video_media_type),
                            {"type": "text", "text": prompt},
                        ],
                        schema=json_schema_for(GenerationResult),
                    )
                    return result.get("js", "// No JS generated")
                except Exception as e:
                    logger.error(f"Step 3 v2 with video failed: {e}")

        # 動画がない場合は最小限のJSを返す
        logger.info("No video available, returning minimal JS")
        return self._generate_minimal_js()
