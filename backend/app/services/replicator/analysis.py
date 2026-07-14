"""
Screenshot structure analysis.

Analyzes screenshot images to extract structure and design information
for use in code generation and refinement.

task_003: temperature を削除（opus-4-8 では 400）、structured outputs 化。
- analyze_screenshot_structured(): AnalysisResult を返す（新 API）
- analyze_screenshot_structure(): AnalysisResult を整形した互換テキストを返す
  （既存呼び出し側 = refinement.py が文字列を期待するため）

task_008修正: Claude API は一辺 8000px 超の画像を 400 で拒否するため
（実測エラー: "At least one of the image dimensions exceed max allowed size:
8000 pixels"）、いずれかの辺が settings.ANALYSIS_MAX_DIMENSION を超える入力は
分析用コピーを縮小して送信し、返ってきた座標（sections の y_start/y_end・
image_regions の x/y/width/height）を 1/scale 倍して原寸座標へ逆スケールする。
build_assets の切出しは常に原寸PNG上で行われるため、座標は原寸空間で返す。
"""
import base64
import io
import json
import logging
from typing import Optional

from anthropic import AsyncAnthropic
from PIL import Image

from app.config import settings

from .prompts.loader import render_prompt
from .schemas import AnalysisResult, ImageRegion, SectionSpec, json_schema_for

logger = logging.getLogger(__name__)


def _prepare_analysis_image(image_data: str, image_type: str) -> tuple[str, float, int, int]:
    """分析用画像の辺長上限（settings.ANALYSIS_MAX_DIMENSION）を保証する。

    いずれかの辺が上限を超える場合、分析用コピーを
    scale = ANALYSIS_MAX_DIMENSION / max(width, height) で縮小（PIL LANCZOS）して
    再エンコードする。上限以内なら入力の base64 をそのまま返す（再エンコードしない）。

    Args:
        image_data: Base64 エンコード済み画像データ
        image_type: "png" または "jpeg"（再エンコード時は同形式を維持）

    Returns:
        (送信用base64, scale, 入力画像の幅, 入力画像の高さ)
        scale は「送信画像の辺長 = 入力画像の辺長 × scale」（縮小不要なら 1.0）
    """
    raw = base64.standard_b64decode(image_data)
    with Image.open(io.BytesIO(raw)) as img:
        width, height = img.size
        limit = settings.ANALYSIS_MAX_DIMENSION
        max_dim = max(width, height)
        if max_dim <= limit:
            return image_data, 1.0, width, height

        scale = limit / max_dim
        new_w = max(1, int(width * scale))
        new_h = max(1, int(height * scale))
        resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    if image_type == "jpeg":
        if resized.mode != "RGB":
            resized = resized.convert("RGB")
        resized.save(buf, format="JPEG", quality=90, optimize=True)
    else:
        resized.save(buf, format="PNG", optimize=True)
    scaled_b64 = base64.standard_b64encode(buf.getvalue()).decode("utf-8")

    logger.info(
        "Analysis image downscaled for API dimension limit: %dx%d -> %dx%d (scale=%.4f)",
        width, height, new_w, new_h, scale,
    )
    return scaled_b64, scale, width, height


def _rescale_analysis_result(
    result: AnalysisResult, scale: float, orig_width: int, orig_height: int
) -> AnalysisResult:
    """縮小画像上の座標を 1/scale 倍して原寸座標へ戻し、画像境界にクランプする。

    scale >= 1.0（縮小していない）なら入力をそのまま返す。
    """
    if scale >= 1.0:
        return result

    inv = 1.0 / scale

    sections = [
        SectionSpec(
            name=sec.name,
            y_start=min(max(0, round(sec.y_start * inv)), orig_height),
            y_end=min(max(0, round(sec.y_end * inv)), orig_height),
            description=sec.description,
        )
        for sec in result.sections
    ]

    regions = []
    for r in result.image_regions:
        x = min(max(0, round(r.x * inv)), orig_width)
        y = min(max(0, round(r.y * inv)), orig_height)
        width = max(0, min(round(r.width * inv), orig_width - x))
        height = max(0, min(round(r.height * inv), orig_height - y))
        regions.append(ImageRegion(x=x, y=y, width=width, height=height, kind=r.kind))

    return AnalysisResult(
        sections=sections,
        image_regions=regions,
        palette=result.palette,
        notes=result.notes,
    )


async def analyze_screenshot_structured(
    image_generator,
    image_path: str,
    image_data: str,
    image_type: str,
) -> Optional[AnalysisResult]:
    """
    スクリーンショットを構造化分析し AnalysisResult を返す。

    Args:
        image_generator: 画像ジェネレーターインスタンス（.model / .async_client を持つ）
        image_path: 画像パス（ログ用）
        image_data: Base64 エンコード済み画像データ
        image_type: 画像タイプ（png/jpeg）

    Returns:
        AnalysisResult、または失敗時 None
    """
    logger.info("=== Phase 1: Screenshot Structure Analysis (structured) ===")

    analysis_prompt = render_prompt("analysis_prompt.j2")
    schema = json_schema_for(AnalysisResult)

    # ジェネレーターの async クライアントを利用（無ければ設定から生成）
    async_client = getattr(image_generator, "async_client", None)
    model = getattr(image_generator, "model", settings.GENERATOR_MODEL_ID)
    if async_client is None:
        async_client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)

    # task_008修正: 一辺が ANALYSIS_MAX_DIMENSION を超える画像は API に 400 で
    # 拒否されるため、分析用コピーを縮小して送信する。座標は応答後に原寸へ
    # 逆スケールする。準備に失敗した場合は従来どおり入力をそのまま送る。
    try:
        send_data, scale, in_width, in_height = _prepare_analysis_image(image_data, image_type)
    except Exception as e:  # noqa: BLE001 - 準備失敗時は従来動作（そのまま送信）
        logger.warning(f"Analysis image preparation failed, sending as-is: {e}")
        send_data, scale, in_width, in_height = image_data, 1.0, 0, 0

    content_blocks: list[dict] = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": f"image/{image_type}",
                "data": send_data,
            },
        },
        {"type": "text", "text": analysis_prompt},
    ]

    # kwargs 経由で呼ぶことで SDK の厳密な TypedDict チェックを避ける
    # （content は実行時 dict を受け付ける）。
    stream_kwargs: dict = {
        "model": model,
        "max_tokens": 8000,
        "messages": [{"role": "user", "content": content_blocks}],
        "extra_body": {
            "output_config": {
                "format": {"type": "json_schema", "schema": schema}
            }
        },
    }

    try:
        async with async_client.messages.stream(**stream_kwargs) as stream:
            message = await stream.get_final_message()

        if message.stop_reason == "refusal":
            logger.error("Screenshot analysis refused by Claude")
            return None
        if message.stop_reason == "max_tokens":
            logger.warning("Screenshot analysis truncated (max_tokens)")

        text = None
        for block in message.content:
            if getattr(block, "type", None) == "text":
                text = getattr(block, "text", None)
                break
        if not text:
            logger.warning("Screenshot analysis returned empty text")
            return None

        result = AnalysisResult.model_validate(json.loads(text))

        # task_008修正: 縮小して送った場合、座標を原寸空間へ逆スケールする
        # （build_assets の切出しは原寸PNG上で行われるため）。
        if scale < 1.0:
            result = _rescale_analysis_result(result, scale, in_width, in_height)

        logger.info(
            "Screenshot analysis completed: %d sections, %d image regions",
            len(result.sections),
            len(result.image_regions),
        )
        return result

    except Exception as e:
        logger.error(f"Screenshot analysis failed: {e}")
        return None


def _format_analysis_text(result: AnalysisResult) -> str:
    """AnalysisResult を refinement 用の互換テキストへ整形する。"""
    lines: list[str] = []
    if result.notes:
        lines.append(result.notes)
        lines.append("")

    if result.sections:
        lines.append("## セクション構成（上から順）")
        for i, sec in enumerate(result.sections, start=1):
            lines.append(
                f"{i}. {sec.name}（y: {sec.y_start}-{sec.y_end}）: {sec.description}"
            )
        lines.append("")

    if result.palette:
        lines.append("## 配色")
        lines.append(", ".join(result.palette))
        lines.append("")

    if result.image_regions:
        lines.append("## 画像領域")
        for r in result.image_regions:
            lines.append(
                f"- {r.kind}: x={r.x}, y={r.y}, w={r.width}, h={r.height}"
            )

    return "\n".join(lines).strip()


async def analyze_screenshot_structure(
    image_generator,
    image_path: str,
    image_data: str,
    image_type: str,
) -> Optional[str]:
    """
    スクリーンショットを詳細分析し、構造・デザイン情報を「整形テキスト」で返す。
    （後方互換 API。内部で analyze_screenshot_structured を呼ぶ）

    Args:
        image_generator: 画像ジェネレーターインスタンス
        image_path: 画像パス
        image_data: Base64 エンコード済み画像データ
        image_type: 画像タイプ（png/jpeg）

    Returns:
        分析結果テキスト（セクション構成・色・レイアウト・テキスト内容）、失敗時 None
    """
    result = await analyze_screenshot_structured(
        image_generator, image_path, image_data, image_type
    )
    if result is None:
        return None
    text = _format_analysis_text(result)
    logger.info(f"Screenshot analysis formatted: {len(text)} chars")
    return text
