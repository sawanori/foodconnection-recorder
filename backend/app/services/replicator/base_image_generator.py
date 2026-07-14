"""
画像ベースジェネレーターの基底クラス

異なるAIモデル（Claude, Gemini等）で共通のインターフェースを提供します。
"""
import base64
import io
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image

from app.config import settings

from .prompts.loader import render_prompt

logger = logging.getLogger(__name__)

# Prompt constants rendered from Jinja2 templates.
# Templates with no variables are rendered once at module load time.
SYSTEM_PROMPT = render_prompt("system_prompt.j2")


def render_generate_prompt(
    *, viewport_width, html_context, design_colors, design_fonts, page_spec_block="", assets_block="", **kwargs
) -> str:
    """Render the main generation prompt template.

    Args:
        page_spec_block: task_007 の PageSpec.to_prompt_block() 出力（GTありの
            場合のみ非空）。空文字列なら generate_prompt.j2 側の
            {% if page_spec_block %} 分岐でテキスト忠実度の代替指示が使われる。
        assets_block: task_008 の assets.build_assets_manifest_block() 出力
            （アセットが1つも無い場合は空文字列）。非空なら generate_prompt.j2
            側の {% if assets_block %} 分岐で実アセット参照の指示が注入される。
    """
    return render_prompt(
        "generate_prompt.j2",
        viewport_width=viewport_width,
        html_context=html_context,
        design_colors=design_colors,
        design_fonts=design_fonts,
        page_spec_block=page_spec_block,
        assets_block=assets_block,
    )


def render_fix_code_prompt(*, diff_report, **kwargs) -> str:
    """Render the fix-code prompt template."""
    return render_prompt("fix_code_prompt.j2", diff_report=diff_report)


def render_semantic_reconstruction_prompt(*, design_colors, design_fonts, html_content, **kwargs) -> str:
    """Render the semantic reconstruction prompt template."""
    return render_prompt(
        "semantic_reconstruction_prompt.j2",
        design_colors=design_colors,
        design_fonts=design_fonts,
        html_content=html_content,
    )


def render_html_cleanup_prompt(*, html_content, **kwargs) -> str:
    """Render the HTML cleanup prompt template."""
    return render_prompt("html_cleanup_prompt.j2", html_content=html_content)


def render_css_from_screenshot_prompt(*, html_content, design_colors, design_fonts, **kwargs) -> str:
    """Render the CSS-from-screenshot prompt template."""
    return render_prompt(
        "css_from_screenshot_prompt.j2",
        html_content=html_content,
        design_colors=design_colors,
        design_fonts=design_fonts,
    )


def render_js_from_video_prompt(*, html_content, css_content, **kwargs) -> str:
    """Render the JS-from-video prompt template."""
    return render_prompt(
        "js_from_video_prompt.j2",
        html_content=html_content,
        css_content=css_content,
    )


# -----------------------------------------------------------------------
# Backward-compatible aliases (string constants) for callers that used
# GENERATE_PROMPT_TEMPLATE.format(...) etc.  These are kept so that
# existing code that imports them continues to work, but new code should
# prefer the render_* functions above.
# -----------------------------------------------------------------------
GENERATE_PROMPT_TEMPLATE = render_prompt(
    "generate_prompt.j2",
    viewport_width="{viewport_width}",
    html_context="{html_context}",
    design_colors="{design_colors}",
    design_fonts="{design_fonts}",
)

FIX_CODE_PROMPT_TEMPLATE = render_prompt(
    "fix_code_prompt.j2",
    diff_report="{diff_report}",
)

SEMANTIC_RECONSTRUCTION_PROMPT_TEMPLATE = render_prompt(
    "semantic_reconstruction_prompt.j2",
    design_colors="{design_colors}",
    design_fonts="{design_fonts}",
    html_content="{html_content}",
)

HTML_CLEANUP_PROMPT = render_prompt(
    "html_cleanup_prompt.j2",
    html_content="{html_content}",
)

CSS_FROM_SCREENSHOT_PROMPT = render_prompt(
    "css_from_screenshot_prompt.j2",
    html_content="{html_content}",
    design_colors="{design_colors}",
    design_fonts="{design_fonts}",
)

JS_FROM_VIDEO_PROMPT = render_prompt(
    "js_from_video_prompt.j2",
    html_content="{html_content}",
    css_content="{css_content}",
)


class ImageGenerationError(Exception):
    """画像生成エラー"""
    pass


class TileRequiredError(ImageGenerationError):
    """
    品質下限（quality>=MIN_JPEG_QUALITY, scale>=MIN_IMAGE_SCALE）を守ったまま
    base64 予算に収められないため、画像をタイル分割する必要があることを示す。

    呼び出し側はこれを捕捉し、encode_image_as_tiles() で縦分割して
    複数 image ブロックとして送る。
    """
    pass


class BaseImageGenerator(ABC):
    """画像ベースジェネレーターの抽象基底クラス"""

    # 隣接タイルのオーバーラップ幅（px）。境界のテキスト・要素の分断を避ける。
    TILE_OVERLAP_PX: int = 40

    @abstractmethod
    async def generate_from_image(
        self,
        image_path: str,
        html_content: Optional[str] = None,
        video_path: Optional[str] = None,
        viewport_width: int = 1366,
        viewport_height: int = 768,
        design_tokens: Optional[Dict] = None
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

        Returns:
            {"html": "...", "css": "...", "js": "..."}

        Raises:
            ImageGenerationError: 生成失敗時
        """
        pass

    @abstractmethod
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
            image_path: オリジナル画像のパス（参照用）

        Returns:
            修正後のコード {"html": "...", "css": "...", "js": "..."}
        """
        pass

    @abstractmethod
    def get_model_name(self) -> str:
        """使用しているモデル名を返す"""
        pass

    async def _call_api_with_image(
        self,
        image_data: str,
        media_type: str,
        prompt: str,
        use_system_prompt: bool = True,
    ) -> Dict[str, str]:
        """
        単一画像ブロックで生成 API を呼び出す（サブクラスで実装）。

        マルチセクション/タイル経路から共通に呼ばれるため基底で宣言する。
        """
        raise NotImplementedError

    async def _call_api_with_tiles(
        self,
        img: Image.Image,
        prompt: str,
        use_system_prompt: bool = True,
    ) -> Dict[str, str]:
        """
        画像を縦タイルに分割し、複数 image ブロックで生成 API を呼び出す
        （サブクラスで実装。既定はタイル非対応として単発エンコードを要求）。
        """
        raise NotImplementedError

    def _prepare_image(self, image_path: str, max_size_bytes: int = 3 * 1024 * 1024) -> tuple[Image.Image, str]:
        """
        画像を前処理（RGB化のみ。フルページのクロップは行わない）

        task_004: フルページスクリーンショットのクロップ（h>w*3→w*2切捨て）を全廃した。
        情報を落とさずに VLM へ渡し、base64 予算に収まらない場合は
        encode_image_as_tiles() で縦分割する方針に統一している。

        Args:
            image_path: 画像ファイルパス
            max_size_bytes: 後方互換のため残す未使用パラメータ

        Returns:
            (処理済みPILイメージ, 画像パス)
        """
        # 画像ファイルの存在確認
        image_file = Path(image_path)
        if not image_file.exists():
            raise ImageGenerationError(f"Image file not found: {image_path}")

        img = Image.open(image_path)
        logger.info(f"Original image size: {img.size}")

        return self._to_rgb(img), image_path

    @staticmethod
    def _to_rgb(img: Image.Image) -> Image.Image:
        """RGBA/その他モードを白背景合成で RGB に変換する（JPEGはアルファ非対応）。"""
        if img.mode == 'RGBA':
            background = Image.new('RGB', img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[3])
            return background
        if img.mode != 'RGB':
            return img.convert('RGB')
        return img

    def _encode_image_to_base64(
        self,
        img: Image.Image,
        max_base64_size_bytes: int = 3_600_000  # 3.6MB（Claude 5MBの70%、安全マージン30%）
    ) -> tuple[str, str]:
        """
        PIL ImageをBase64エンコード（品質下限を守る非破壊エンコード）

        task_004: 品質下限ポリシー。PNG → JPEG q90 → ... と下げる試行を
        「quality >= MIN_JPEG_QUALITY かつ scale >= MIN_IMAGE_SCALE の範囲」に
        制限する。範囲内で base64 予算に収まらなければ TileRequiredError を送出し、
        呼び出し側でタイル分割にフォールバックさせる（品質劣化させない）。

        Args:
            img: PILイメージ
            max_base64_size_bytes: Base64エンコード後の最大サイズ（デフォルト3.6MB）

        Returns:
            (base64エンコードされた画像データ, メディアタイプ)

        Raises:
            TileRequiredError: 品質下限を守ったまま予算に収められない場合
        """
        img = self._to_rgb(img)

        # 高品質PNG（可逆）でまず試す
        base64_data, base64_size = self._encode_png(img)
        if base64_size <= max_base64_size_bytes:
            logger.info(
                f"PNG size: base64={base64_size/1024/1024:.2f}MB (OK)"
            )
            return base64_data, "image/png"

        logger.info(f"PNG too large (base64={base64_size/1024/1024:.2f}MB), trying JPEG within quality floor...")
        # 品質下限内での JPEG エンコード（超過時は TileRequiredError）
        return self._encode_jpeg_within_floor(img, max_base64_size_bytes), "image/jpeg"

    @staticmethod
    def _encode_png(img: Image.Image) -> tuple[str, int]:
        """PNG エンコードして (base64, base64バイト長) を返す。"""
        buffer = io.BytesIO()
        img.save(buffer, format='PNG', optimize=True)
        data = buffer.getvalue()
        base64_data = base64.standard_b64encode(data).decode("utf-8")
        return base64_data, len(base64_data.encode('utf-8'))

    @staticmethod
    def _encode_jpeg(img: Image.Image, quality: int) -> tuple[str, int]:
        """指定 quality で JPEG エンコードして (base64, base64バイト長) を返す。"""
        buffer = io.BytesIO()
        img.save(buffer, format='JPEG', quality=quality, optimize=True)
        data = buffer.getvalue()
        base64_data = base64.standard_b64encode(data).decode("utf-8")
        return base64_data, len(base64_data.encode('utf-8'))

    def _encode_jpeg_within_floor(
        self,
        img: Image.Image,
        max_base64_size_bytes: int,
    ) -> str:
        """
        品質下限（quality>=MIN_JPEG_QUALITY, scale>=MIN_IMAGE_SCALE）を守りながら
        JPEG エンコードを試み、予算に収まる最初の base64 を返す。

        試行順: (scale=1.0, q=95→...→MIN_JPEG_QUALITY) → (scale をMIN_IMAGE_SCALEまで
        0.02刻みで下げつつ各点で q=95→MIN_JPEG_QUALITY)。すべて超過なら TileRequiredError。

        Raises:
            TileRequiredError: 下限内で予算に収まらない場合
        """
        min_quality = settings.MIN_JPEG_QUALITY
        min_scale = settings.MIN_IMAGE_SCALE

        # スケール候補: 1.0 から min_scale まで（0.02刻み、必ず min_scale を含める）
        scales = [1.0]
        s = 1.0
        while s - 0.02 >= min_scale - 1e-9:
            s = round(s - 0.02, 4)
            scales.append(s)
        if scales[-1] > min_scale:
            scales.append(min_scale)

        smallest_seen = None  # (base64_size, base64_data) の最小候補（エラーメッセージ用）
        for scale in scales:
            if scale >= 1.0:
                resized = img
            else:
                new_width = max(1, int(img.width * scale))
                new_height = max(1, int(img.height * scale))
                resized = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

            for quality in range(95, min_quality - 1, -5):
                base64_data, base64_size = self._encode_jpeg(resized, quality)
                if smallest_seen is None or base64_size < smallest_seen[0]:
                    smallest_seen = (base64_size, base64_data)
                if base64_size <= max_base64_size_bytes:
                    logger.info(
                        f"JPEG within floor: base64={base64_size/1024/1024:.2f}MB "
                        f"(scale={scale:.2f}, quality={quality}) (OK)"
                    )
                    return base64_data

        # 下限を守ったまま収まらなかった → タイル分割が必要
        smallest_mb = (smallest_seen[0] / 1024 / 1024) if smallest_seen else 0.0
        raise TileRequiredError(
            f"Cannot fit image in base64 budget "
            f"({max_base64_size_bytes/1024/1024:.2f}MB) while keeping "
            f"quality>={min_quality} and scale>={min_scale} "
            f"(smallest tried={smallest_mb:.2f}MB, image={img.size}); tiling required"
        )

    def encode_image_as_tiles(
        self,
        img: Image.Image,
        max_base64_size_bytes: int = 3_600_000,
    ) -> List[dict]:
        """
        画像を縦に分割し、各タイルが品質下限を守ったまま base64 予算に収まるようにする。

        制約:
        - 各タイルの長辺 <= MAX_TILE_LONG_EDGE（claude-opus-4-8 vision の縮小境界 2576px）
        - 各タイルが品質下限内（quality>=MIN_JPEG_QUALITY, scale>=MIN_IMAGE_SCALE）で
          base64 予算に収まる
        - 隣接タイルは TILE_OVERLAP_PX(=40px) オーバーラップする（境界のテキスト・要素の
          分断を避けるため）
        - タイルの y範囲の和集合は画像全体（0..height）をカバーする

        Args:
            img: PILイメージ
            max_base64_size_bytes: 1タイルあたりの Base64 最大サイズ

        Returns:
            [{"data": b64, "media_type": ..., "y_start": int, "y_end": int}, ...]
            （上から順）

        Raises:
            ImageGenerationError: タイル数が MAX_TILES_PER_REQUEST を超える場合
                （異常に長大なページ）
        """
        img = self._to_rgb(img)
        width, height = img.size
        overlap = self.TILE_OVERLAP_PX
        max_tiles = settings.MAX_TILES_PER_REQUEST

        # 1タイルの最大コンテンツ高さ（長辺制約）。幅も長辺に含めて評価する。
        # 長辺は max(width, tile_height) なので、tile_height の上限は MAX_TILE_LONG_EDGE。
        max_tile_height = settings.MAX_TILE_LONG_EDGE

        # 必要タイル数を長辺制約から見積もり、境界を等間隔で決める。
        # まず高さ方向の必要分割数（オーバーラップ込みで全域をカバー）。
        num_tiles = max(1, -(-height // max_tile_height))  # ceil(height / max_tile_height)

        while True:
            if num_tiles > max_tiles:
                raise ImageGenerationError(
                    f"Image too tall to tile within {max_tiles} tiles "
                    f"(size={img.size}, need>{num_tiles}); abnormally long page"
                )

            boundaries = self._tile_boundaries(height, num_tiles, overlap)
            tiles: List[dict] = []
            need_more = False
            for y_start, y_end in boundaries:
                tile_img = img.crop((0, y_start, width, y_end))
                try:
                    data, media_type = self._encode_image_to_base64(
                        tile_img, max_base64_size_bytes=max_base64_size_bytes
                    )
                except TileRequiredError:
                    # このタイルは品質下限内で収まらない → 分割数を増やして再試行
                    need_more = True
                    break
                tiles.append(
                    {
                        "data": data,
                        "media_type": media_type,
                        "y_start": y_start,
                        "y_end": y_end,
                    }
                )

            if need_more:
                num_tiles += 1
                continue

            logger.info(
                f"Tiled image into {len(tiles)} tiles "
                f"(size={img.size}, overlap={overlap}px)"
            )
            return tiles

    @staticmethod
    def _tile_boundaries(height: int, num_tiles: int, overlap: int) -> List[tuple[int, int]]:
        """
        画像高さを num_tiles 個の (y_start, y_end) に分割する。

        - 各タイルは前後 overlap px ずつ隣接タイルと重なる（端タイルは外側に重ならない）
        - 和集合は 0..height を隙間なくカバーする
        """
        base = height / num_tiles
        boundaries: List[tuple[int, int]] = []
        for i in range(num_tiles):
            core_start = int(round(i * base))
            core_end = int(round((i + 1) * base)) if i < num_tiles - 1 else height
            y_start = max(0, core_start - (overlap if i > 0 else 0))
            y_end = min(height, core_end + (overlap if i < num_tiles - 1 else 0))
            boundaries.append((y_start, y_end))
        return boundaries


def create_image_generator(model_type: str = "claude") -> BaseImageGenerator:
    """
    画像ジェネレーターのファクトリ関数

    Args:
        model_type: "claude" または "gemini"

    Returns:
        BaseImageGenerator のインスタンス

    Raises:
        ValueError: 不明なmodel_typeの場合
    """
    if model_type == "claude":
        from .claude_image_generator import ClaudeImageGenerator
        return ClaudeImageGenerator()
    elif model_type == "gemini":
        from .gemini_image_generator import GeminiImageGenerator
        return GeminiImageGenerator()
    else:
        raise ValueError(f"Unknown model type: {model_type}. Supported: 'claude', 'gemini'")
