"""
マルチセクション画像ジェネレーター（task_009: 名前空間 + 決定的アセンブラ）。

フルページスクリーンショットを SectionPlan の y 範囲で切出して各セクションの
**HTML断片**（ルート <section class="sec-{i}">）を生成し、
section_pipeline.assemble で決定的に結合する。

旧マージ実装（文字列連結 + 正規表現タグ修復）は廃止した。セクション CSS は
生成後に `validate_and_scope_css` で名前空間検証・自動プレフィックスし、
「自動変換不能」警告が出た場合のみ当該セクションを1回だけ再生成する。
"""
import logging
from typing import TYPE_CHECKING, Dict, Optional

from PIL import Image

from .base_image_generator import (
    BaseImageGenerator,
    ImageGenerationError,
    TileRequiredError,
)
from .prompts.loader import render_prompt
from .section_pipeline import (
    SectionPlan,
    validate_and_scope_css,
    wrap_js_iife,
)

if TYPE_CHECKING:
    from .page_spec import PageSpec

logger = logging.getLogger(__name__)

# SectionPlan ベースの切出し時のオーバーラップ（px）。境界要素の分断を避ける。
SECTION_CROP_OVERLAP_PX = 40


def render_section_prompt_first(
    *,
    design_colors,
    design_fonts,
    viewport_width,
    page_spec_block="",
    assets_block="",
    section_index=0,
    token_vars="",
    **kwargs,
) -> str:
    """Render the first-section prompt (fragment-only, namespaced).

    Args:
        section_index: このセクションの 0 始まり番号（class="sec-{index}" に対応）。
        token_vars: tokens.css で定義済みの CSS 変数名一覧（カンマ区切り文字列）。
        page_spec_block: task_007 の PageSpec.to_prompt_block() 出力（GTありのみ非空）。
        assets_block: task_008 の assets.build_assets_manifest_block() 出力（無ければ空）。
    """
    return render_prompt(
        "section_prompt_first.j2",
        design_colors=design_colors,
        design_fonts=design_fonts,
        viewport_width=viewport_width,
        page_spec_block=page_spec_block,
        assets_block=assets_block,
        section_index=section_index,
        token_vars=token_vars,
    )


def render_section_prompt_middle(
    *,
    section_num,
    design_colors,
    design_fonts,
    image_start_num,
    page_spec_block="",
    assets_block="",
    section_index=0,
    token_vars="",
    **kwargs,
) -> str:
    """Render a middle-section prompt (fragment-only, namespaced)."""
    return render_prompt(
        "section_prompt_middle.j2",
        section_num=section_num,
        design_colors=design_colors,
        design_fonts=design_fonts,
        image_start_num=image_start_num,
        page_spec_block=page_spec_block,
        assets_block=assets_block,
        section_index=section_index,
        token_vars=token_vars,
    )


def render_section_prompt_last(
    *,
    design_colors,
    image_start_num,
    page_spec_block="",
    assets_block="",
    section_index=0,
    token_vars="",
    design_fonts="",
    **kwargs,
) -> str:
    """Render the last-section prompt (fragment-only, namespaced)."""
    return render_prompt(
        "section_prompt_last.j2",
        design_colors=design_colors,
        image_start_num=image_start_num,
        page_spec_block=page_spec_block,
        assets_block=assets_block,
        section_index=section_index,
        token_vars=token_vars,
        design_fonts=design_fonts,
    )


# Backward-compatible string constants for callers that use .format().
SECTION_PROMPT_FIRST = render_prompt(
    "section_prompt_first.j2",
    design_colors="{design_colors}",
    design_fonts="{design_fonts}",
    viewport_width="{viewport_width}",
    section_index="{section_index}",
    token_vars="",
)

SECTION_PROMPT_MIDDLE = render_prompt(
    "section_prompt_middle.j2",
    section_num="{section_num}",
    design_colors="{design_colors}",
    design_fonts="{design_fonts}",
    image_start_num="{image_start_num}",
    section_index="{section_index}",
    token_vars="",
)

SECTION_PROMPT_LAST = render_prompt(
    "section_prompt_last.j2",
    design_colors="{design_colors}",
    image_start_num="{image_start_num}",
    section_index="{section_index}",
    token_vars="",
)


def crop_section(img: Image.Image, plan: SectionPlan, overlap: int = SECTION_CROP_OVERLAP_PX) -> Image.Image:
    """SectionPlan の y 範囲（前後 overlap 込み）で画像を切出す。

    先頭・末尾セクションは外側にオーバーラップを付けない。
    """
    width, height = img.size
    is_first = plan.y_start <= 0
    is_last = plan.y_end >= height
    y0 = max(0, plan.y_start - (0 if is_first else overlap))
    y1 = min(height, plan.y_end + (0 if is_last else overlap))
    if y1 <= y0:
        y0 = max(0, min(plan.y_start, height - 1))
        y1 = min(height, y0 + 1)
    return img.crop((0, y0, width, y1))


def _ensure_section_root(html: str, section_index: int) -> str:
    """html 断片が `class="sec-{index}"` を含まない場合、その class を付けた
    <section> でラップする（CSS の名前空間スコープが機能するように保証する）。

    - 断片が `<!DOCTYPE`/`<html`/`<body` を含む（誤って全文出力された）場合は、
      body 内相当をそのまま名前空間 section でラップする（アセンブラのスケルトンと
      二重化しないよう、開閉タグはここでは剥がさず、ラッパ class の存在だけ保証する）。
    """
    ns_class = f"sec-{section_index}"
    stripped = html.strip()
    if not stripped:
        return f'<section class="{ns_class}"></section>'
    if ns_class in stripped:
        return stripped
    return f'<section class="{ns_class}">\n{stripped}\n</section>'


def scope_section_result(result: Dict[str, str], section_index: int) -> tuple[Dict[str, str], list[str]]:
    """1セクションの生成結果を名前空間スコープ済みの断片へ整える。

    - html はルートに `class="sec-{index}"` を保証する（無ければラップ）。
    - css を validate_and_scope_css で `.sec-{index}` へスコープする。
    - js を IIFE で包む。

    Returns:
        (整形済み result, CSS 検証の警告リスト)
    """
    ns = f"sec-{section_index}"
    scoped_css, warnings = validate_and_scope_css(result.get("css", ""), ns)
    wrapped_js = wrap_js_iife(result.get("js", ""), ns)
    return (
        {
            "html": _ensure_section_root(result.get("html", ""), section_index),
            "css": scoped_css,
            "js": wrapped_js,
        },
        warnings,
    )


class MultiSectionGenerator:
    """複数セクションに分割して画像から生成するジェネレーター"""

    def __init__(self, base_generator: BaseImageGenerator, num_sections: int = 3):
        """
        Args:
            base_generator: ベースとなる画像ジェネレーター
            num_sections: 分割するセクション数（3-8）。SectionPlan を使う新フローでは
                フォールバックの目安としてのみ使用され、実際の分割数は plan_sections が決める。
        """
        self.generator = base_generator
        self.num_sections = max(3, min(8, num_sections))
        logger.info(f"Multi-section generator initialized with {self.num_sections} sections")

    async def generate_from_fullpage(
        self,
        image_path: str,
        design_tokens: Optional[dict] = None,
        video_path: Optional[str] = None,
        page_spec: Optional["PageSpec"] = None,
    ) -> Dict[str, str]:
        """
        フルページ画像から SectionPlan ベースで分割生成し、決定的に結合する。

        Args:
            image_path: 画像ファイルパス
            design_tokens: デザイン要素
            video_path: 動画ファイルパス（未使用。互換のため残す）
            page_spec: task_007 の PageSpec（GTありの場合のみ）

        Returns:
            assemble による {"html", "css", "js"}
        """
        from .page_spec import PageSpec  # noqa: F401 - 型/文脈用
        from .section_pipeline import assemble, build_tokens_css, plan_sections, token_var_names

        img = Image.open(image_path)
        img = self.generator._to_rgb(img)
        width, height = img.size
        logger.info(f"Full page image size: {img.size}")

        plans = plan_sections(None, height, width, page_spec=page_spec)
        logger.info(f"Planned {len(plans)} sections")

        tokens_css = build_tokens_css(page_spec, None)
        token_vars = ", ".join(token_var_names(tokens_css))

        if design_tokens:
            design_colors = ", ".join(design_tokens.get("colors", []))
            design_fonts = ", ".join(design_tokens.get("fonts", []))
        else:
            design_colors = "(画像から推測)"
            design_fonts = "(画像から推測)"

        page_spec_block = page_spec.to_prompt_block() if page_spec else ""

        scoped_results: list[Dict[str, str]] = []
        for plan in plans:
            section_img = crop_section(img, plan)
            prompt = self._build_section_prompt(
                plan,
                len(plans),
                design_colors=design_colors,
                design_fonts=design_fonts,
                page_spec_block=page_spec_block,
                assets_block="",
                token_vars=token_vars,
            )
            result = await self._generate_section(section_img, prompt, section_number=plan.index + 1)
            scoped, _warnings = scope_section_result(result, plan.index)
            scoped_results.append(scoped)

        page_title = _page_title_from_page_spec(page_spec)
        return assemble(scoped_results, tokens_css, page_title)

    def _build_section_prompt(
        self,
        plan: SectionPlan,
        total_sections: int,
        *,
        design_colors: str,
        design_fonts: str,
        page_spec_block: str,
        assets_block: str,
        token_vars: str,
    ) -> str:
        """SectionPlan の位置（先頭/中間/末尾）に応じたプロンプトをレンダリングする。"""
        if plan.index == 0:
            return render_section_prompt_first(
                viewport_width=1366,
                design_colors=design_colors,
                design_fonts=design_fonts,
                page_spec_block=page_spec_block,
                assets_block=assets_block,
                section_index=plan.index,
                token_vars=token_vars,
            )
        if plan.index == total_sections - 1:
            return render_section_prompt_last(
                image_start_num=plan.index * 10 + 1,
                design_colors=design_colors,
                design_fonts=design_fonts,
                page_spec_block=page_spec_block,
                assets_block=assets_block,
                section_index=plan.index,
                token_vars=token_vars,
            )
        return render_section_prompt_middle(
            section_num=plan.index + 1,
            image_start_num=plan.index * 10 + 1,
            design_colors=design_colors,
            design_fonts=design_fonts,
            page_spec_block=page_spec_block,
            assets_block=assets_block,
            section_index=plan.index,
            token_vars=token_vars,
        )

    async def _send_section(
        self,
        img: Image.Image,
        prompt: str,
        section_number: int,
    ) -> Dict[str, str]:
        """
        1セクション画像を送信して生成する。

        品質下限保証版の _encode_image_to_base64 を使い、下限内で base64 予算に
        収まらない場合は encode_image_as_tiles でサブタイル化し、複数 image ブロック＋
        タイル説明テキストで送る。マルチセクション時はセクション専用プロンプトを使うため
        システムプロンプトは無効化する（プロンプト競合を防ぐ）。
        """
        try:
            image_data, media_type = self.generator._encode_image_to_base64(img)
        except TileRequiredError:
            logger.info(
                f"Section {section_number}: exceeds budget within quality floor, "
                f"sub-tiling (size={img.size})"
            )
            return await self.generator._call_api_with_tiles(
                img, prompt, use_system_prompt=False
            )

        base64_size = len(image_data.encode('utf-8')) / 1024 / 1024
        logger.info(f"Section {section_number}: Base64 size = {base64_size:.2f}MB")

        return await self.generator._call_api_with_image(
            image_data, media_type, prompt, use_system_prompt=False
        )

    async def _generate_section(
        self,
        img: Image.Image,
        prompt: str,
        section_number: int = 0,
        max_retries: int = 3,
        retry_delay_base: float = 2.0
    ) -> Dict[str, str]:
        """
        セクションを生成（リトライ機能付き）

        Args:
            img: セクション画像
            prompt: 生成プロンプト
            section_number: セクション番号（ログ用）
            max_retries: 最大リトライ回数
            retry_delay_base: リトライ遅延の基数（秒）

        Returns:
            生成されたコード

        Raises:
            ImageGenerationError: 全リトライ失敗時
        """
        import asyncio

        import anthropic

        last_exception: Optional[Exception] = None

        for attempt in range(max_retries):
            try:
                logger.info(f"Section {section_number}: Attempt {attempt+1}/{max_retries}")

                result = await self._send_section(img, prompt, section_number)

                logger.info(f"Section {section_number}: Success on attempt {attempt+1}")
                return result

            except anthropic.APIError as e:
                last_exception = e
                error_message = str(e)

                # レート制限エラー
                if "rate_limit" in error_message.lower() or "429" in error_message:
                    logger.warning(f"Section {section_number}: Rate limit on attempt {attempt+1}")
                    if attempt < max_retries - 1:
                        # レート制限の場合はより長く待機
                        delay = retry_delay_base ** (attempt + 2)
                        logger.info(f"Section {section_number}: Waiting {delay:.1f}s for rate limit...")
                        await asyncio.sleep(delay)
                        continue

                # その他のAPIエラー
                else:
                    logger.error(f"Section {section_number}: API error on attempt {attempt+1}: {error_message}")
                    if attempt < max_retries - 1:
                        delay = retry_delay_base ** attempt
                        logger.info(f"Section {section_number}: Retrying after {delay:.1f}s...")
                        await asyncio.sleep(delay)
                        continue

            except Exception as e:
                last_exception = e
                logger.error(
                    f"Section {section_number}: Unexpected error on attempt {attempt+1}: {e}",
                    exc_info=True
                )
                if attempt < max_retries - 1:
                    delay = retry_delay_base ** attempt
                    logger.info(f"Section {section_number}: Retrying after {delay:.1f}s...")
                    await asyncio.sleep(delay)
                    continue

        # 全リトライ失敗
        logger.error(f"Section {section_number}: All {max_retries} attempts failed")
        raise ImageGenerationError(
            f"Section {section_number} generation failed after {max_retries} attempts: {last_exception}"
        )


def _page_title_from_page_spec(page_spec: Optional["PageSpec"]) -> str:
    """PageSpec の先頭 h1（無ければ先頭テキスト）をページタイトルに使う。"""
    if page_spec is None:
        return "Replicated Page"
    for h in page_spec.headings:
        if h.get("level") == 1 and h.get("text"):
            return str(h["text"])
    if page_spec.text_inventory:
        return page_spec.text_inventory[0]
    return "Replicated Page"
