"""
評価ハーネス（レンダリング → 比較 → CFS 算出）

生成された HTML/CSS/JS を Playwright でレンダリングし、対象スクリーンショットと
ピクセル単位で比較して Composite Fidelity Score (CFS) を算出する。

CFS = 0.6 * 視覚類似度（セクション別加重平均 × 高さ比）
    + 0.3 * テキスト忠実度（可視テキストの文字レベル F1）
    + 0.1 * アセット被覆率（ローカル相対パス参照の割合）

テキスト忠実度が算出できない（source.html が無い）場合は
CFS = 0.9 * 視覚 + 0.1 * アセット被覆率 に配分を切り替える。

task_008 での拡張（CFS 計算式・既存メトリクスの意味は変更しない、追加のみ）:
  - asset_coverage: ローカル参照先ファイルの実在チェックを追加（generated_dir 起点で
    解決できないローカル参照は無効扱いにする）
  - mask_regions: 視覚比較前に両画像の該当矩形を同一のニュートラルグレーで塗りつぶす
    オプション（生成アセットは原本と画素一致しないため、レイアウト/テキストの
    忠実度評価を汚染しないようにする）
  - text_f1_inventory: source_html がある場合、比較対象を PageSpec.text_inventory の
    結合文字列にした追加の F1（既存 text_f1・CFS 計算式には影響しない、参考値）
"""
import html as html_module
import io
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw

from app.errors import AppError

from .image_comparator import ImageComparator
from .page_spec import build_page_spec

logger = logging.getLogger(__name__)


class EvaluationError(AppError):
    """評価ハーネスでのハードフェイル（レンダリング未完了等）を表す。

    空白ページを撮影してスコアリングしてしまう事故を防ぐため、goto が
    全戦略で失敗し、かつページが実質未ロード（about:blank のまま等）の
    場合にこの例外を送出する。
    """

    pass

# 対象スクリーンショットの縦分割数（境界指定が無い場合のデフォルト）。
# config.EVAL_SECTION_COUNT で上書きされるが、モジュール単体でも動くよう既定値を持つ。
DEFAULT_SECTION_COUNT = 6

# 外部プレースホルダとして無効扱いにする画像ホスト。
_EXTERNAL_PLACEHOLDER_HOSTS = (
    "picsum.photos",
    "placehold.co",
    "placehold.it",
    "placeholder.com",
    "via.placeholder.com",
    "dummyimage.com",
    "unsplash.it",
    "loremflickr.com",
    "placekitten.com",
    "placebear.com",
)


@dataclass
class EvalResult:
    """評価結果。

    Attributes:
        cfs: Composite Fidelity Score (0-100)
        visual_overall: 視覚類似度（セクション平均 × 高さ比、0-100）
        visual_sections: セクション別視覚類似度のリスト（0-100）
        text_f1: 可視テキストの文字レベル F1（0-100）。GT が無ければ None
        asset_coverage: ローカルアセット参照の割合（0-100）
        height_ratio: 高さ比 min(h)/max(h)（0-1）
        details: 補助情報（寸法・診断・比較サイズ等）
    """

    cfs: float
    visual_overall: float
    visual_sections: list[float]
    text_f1: Optional[float]
    asset_coverage: float
    height_ratio: float
    details: dict[str, Any] = field(default_factory=dict)
    text_f1_inventory: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "cfs": self.cfs,
            "visual_overall": self.visual_overall,
            "visual_sections": self.visual_sections,
            "text_f1": self.text_f1,
            "asset_coverage": self.asset_coverage,
            "height_ratio": self.height_ratio,
            "details": self.details,
            "text_f1_inventory": self.text_f1_inventory,
        }


async def render_page(html_dir: str, viewport_width: int) -> bytes:
    """生成された index.html を Playwright でレンダリングしフルページ PNG を返す。

    Args:
        html_dir: index.html を含むディレクトリ（相対パス可。内部で絶対化する）
        viewport_width: ビューポート幅（px）

    Returns:
        フルページスクリーンショットの PNG バイト列

    Raises:
        FileNotFoundError: index.html が存在しない場合
        EvaluationError: goto が全戦略で失敗し、かつページが実質未ロード
            （about:blank のまま等）の場合。空白ページを撮影してしまう事故を防ぐ。

    Notes:
        タイムアウトだがコンテンツ自体はロード済み（外部画像の遅延読み込み等）の
        ケースでは、従来どおり撮影を続行する（best-effort）。
    """
    from playwright.async_api import async_playwright

    # 相対パスのまま file:// URL を組み立てると net::ERR_INVALID_URL になり、
    # goto 失敗が「撮影は続行」ロジックに握りつぶされて空白ページを採点して
    # しまうため、必ず絶対パス化してから index.html の存在を確認する。
    resolved_dir = Path(html_dir).resolve()
    index_path = resolved_dir / "index.html"
    if not index_path.exists():
        raise FileNotFoundError(f"index.html not found in {resolved_dir}")

    file_url = index_path.as_uri()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                viewport={"width": viewport_width, "height": 900}
            )
            page = await context.new_page()

            # アセット欠落・JS 例外でも撮影を続けたいので例外は握りつぶすが、
            # goto が全戦略で失敗しページが実質未ロードのままなら空白ページを
            # 撮影せずハードフェイルとして例外を送出する。
            goto_succeeded = False
            last_error: Optional[Exception] = None
            try:
                await page.goto(file_url, wait_until="networkidle", timeout=30000)
                goto_succeeded = True
            except Exception as e:  # noqa: BLE001 - best-effort レンダリング
                logger.warning("networkidle 待機に失敗（撮影は続行を試みる）: %s", e)
                last_error = e
                try:
                    await page.goto(file_url, wait_until="load", timeout=30000)
                    goto_succeeded = True
                except Exception as e2:  # noqa: BLE001
                    logger.warning("load 待機にも失敗（撮影は続行を試みる）: %s", e2)
                    last_error = e2

            if not goto_succeeded and page.url in ("about:blank", ""):
                await context.close()
                raise EvaluationError(
                    f"ページのロードに失敗し、実質未ロード（url={page.url!r}）のため"
                    f"撮影を中止します: {file_url} (最終エラー: {last_error})"
                )

            # レンダリング完了のための追加待機。
            await page.wait_for_timeout(500)

            screenshot = await page.screenshot(full_page=True)
            await context.close()
            return screenshot
        finally:
            await browser.close()


async def evaluate(
    generated_dir: str,
    target_screenshot_path: str,
    source_html_path: Optional[str] = None,
    section_boundaries: Optional[list[int]] = None,
    mask_regions: Optional[list[dict]] = None,
) -> EvalResult:
    """生成物を評価し EvalResult を返す。

    Args:
        generated_dir: 生成された index.html/styles.css/script.js を含むディレクトリ
        target_screenshot_path: 対象（ground truth）スクリーンショット PNG のパス
        source_html_path: 対象の source.html（あればテキスト F1 を算出）
        section_boundaries: 対象画像のセクション境界 y 座標リスト（無ければ等分）
        mask_regions: 画像領域マスク（task_008）。指定時、視覚比較の前に両画像の
            該当矩形（対象画像の座標系、{"x","y","width","height"} の dict）を
            同一のニュートラルグレーで塗りつぶしてから比較する。生成アセット
            （gpt-image-2 生成物・切出し画像）は原本と画素一致しないため、
            この領域を比較対象から実質除外してレイアウト・テキストの忠実度
            評価を汚染しないようにする。生成側は対象と同じ座標系（幅を揃えた後）
            でマスクする。

    Returns:
        EvalResult
    """
    from app.config import settings

    viewport_width = settings.EVAL_VIEWPORT_WIDTH
    section_count = settings.EVAL_SECTION_COUNT

    # 1) 生成側をレンダリング。
    generated_png = await render_page(generated_dir, viewport_width)

    # 2) 対象スクショを読み込み。
    with open(target_screenshot_path, "rb") as f:
        target_png = f.read()

    gen_img = Image.open(io.BytesIO(generated_png)).convert("RGB")
    tgt_img = Image.open(io.BytesIO(target_png)).convert("RGB")

    # 3) 幅を対象に合わせる（生成側をリサイズ）。
    if gen_img.width != tgt_img.width and gen_img.width > 0:
        new_h = max(1, round(gen_img.height * tgt_img.width / gen_img.width))
        gen_img = gen_img.resize((tgt_img.width, new_h), Image.Resampling.LANCZOS)

    # 3.5) 画像領域マスク（task_008）: 両画像の該当矩形を同一グレーで塗りつぶす。
    # 幅を揃えた後（同一座標系）に適用するため、この位置で行う。
    if mask_regions:
        gen_img = _apply_mask(gen_img, mask_regions)
        tgt_img = _apply_mask(tgt_img, mask_regions)

    # 4) 高さ比。
    gen_h = gen_img.height
    tgt_h = tgt_img.height
    if max(gen_h, tgt_h) == 0:
        height_ratio = 0.0
    else:
        height_ratio = min(gen_h, tgt_h) / max(gen_h, tgt_h)

    # 5) セクション別視覚類似度。
    visual_sections = _compare_sections(
        gen_img, tgt_img, section_boundaries, section_count
    )

    if visual_sections:
        section_mean = sum(visual_sections) / len(visual_sections)
    else:
        section_mean = 0.0

    visual_overall = round(section_mean * height_ratio, 2)

    # 6) テキスト忠実度（F1）。
    text_f1: Optional[float] = None
    text_f1_inventory: Optional[float] = None
    generated_html_path = os.path.join(generated_dir, "index.html")
    if source_html_path and os.path.exists(source_html_path) and os.path.exists(generated_html_path):
        with open(generated_html_path, encoding="utf-8", errors="replace") as f:
            gen_html = f.read()
        with open(source_html_path, encoding="utf-8", errors="replace") as f:
            src_html = f.read()
        text_f1 = round(_char_f1(_extract_visible_text(gen_html), _extract_visible_text(src_html)) * 100, 2)

        # task_008: 追加メトリクス text_f1_inventory。既存 text_f1（生HTML全文抽出
        # 同士の比較）とは別に、比較対象を PageSpec.text_inventory の結合文字列に
        # した F1 を追加で算出する（既存 text_f1・CFS 計算式は変更しない）。
        try:
            page_spec = build_page_spec(src_html)
            inventory_text = "".join(page_spec.text_inventory)
            text_f1_inventory = round(
                _char_f1(_extract_visible_text(gen_html), inventory_text) * 100, 2
            )
        except Exception as e:  # noqa: BLE001 - 補助メトリクスの失敗で評価全体を止めない
            logger.warning("text_f1_inventory の算出に失敗しました: %s", e)
            text_f1_inventory = None

    # 7) アセット被覆率（task_008: ローカル参照の実在チェックを追加）。
    asset_coverage = 0.0
    if os.path.exists(generated_html_path):
        with open(generated_html_path, encoding="utf-8", errors="replace") as f:
            gen_html_for_assets = f.read()
        css_text = _read_optional(os.path.join(generated_dir, "styles.css"))
        asset_coverage = round(
            _asset_coverage(gen_html_for_assets, css_text, base_dir=generated_dir) * 100, 2
        )
    else:
        asset_coverage = 100.0  # HTML が無ければ画像要素0扱い

    # 8) CFS 合成。
    visual_frac = visual_overall / 100.0
    asset_frac = asset_coverage / 100.0
    if text_f1 is None:
        cfs = 0.9 * visual_frac + 0.1 * asset_frac
    else:
        text_frac = text_f1 / 100.0
        cfs = 0.6 * visual_frac + 0.3 * text_frac + 0.1 * asset_frac
    cfs = round(cfs * 100, 2)

    details: dict[str, Any] = {
        "generated_dir": generated_dir,
        "target_screenshot_path": target_screenshot_path,
        "source_html_path": source_html_path,
        "viewport_width": viewport_width,
        "section_count": section_count,
        "generated_dimensions": {"width": gen_img.width, "height": gen_h},
        "target_dimensions": {"width": tgt_img.width, "height": tgt_h},
        "section_mean": round(section_mean, 2),
        "mask_regions_applied": len(mask_regions) if mask_regions else 0,
    }

    result = EvalResult(
        cfs=cfs,
        visual_overall=visual_overall,
        visual_sections=visual_sections,
        text_f1=text_f1,
        asset_coverage=asset_coverage,
        height_ratio=round(height_ratio, 4),
        details=details,
        text_f1_inventory=text_f1_inventory,
    )
    logger.info(
        "評価完了: cfs=%.2f visual=%.2f text_f1=%s asset=%.2f text_f1_inventory=%s",
        cfs,
        visual_overall,
        text_f1,
        asset_coverage,
        text_f1_inventory,
    )
    return result


def _apply_mask(img: Image.Image, mask_regions: list[dict]) -> Image.Image:
    """指定矩形をニュートラルグレーで塗りつぶした画像のコピーを返す。

    画像範囲外にはみ出す矩形はクランプする。元画像は変更しない。
    """
    masked = img.copy()
    draw = ImageDraw.Draw(masked)
    neutral_gray = (128, 128, 128)
    for region in mask_regions:
        try:
            x0 = max(0, int(region["x"]))
            y0 = max(0, int(region["y"]))
            x1 = min(masked.width, x0 + int(region["width"]))
            y1 = min(masked.height, y0 + int(region["height"]))
        except (KeyError, TypeError, ValueError):
            continue
        if x1 <= x0 or y1 <= y0:
            continue
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=neutral_gray)
    return masked


def _compare_sections(
    gen_img: Image.Image,
    tgt_img: Image.Image,
    section_boundaries: Optional[list[int]],
    section_count: int,
) -> list[float]:
    """同一 y 帯同士をセクション比較し、各セクションの類似度リストを返す。

    幅は既に揃っている前提。各セクションは対象画像の y 帯で定義し、
    生成側は「重なる高さ範囲のみ」を切り出して比較する。生成側にその
    帯が存在しない（高さ不足）場合はスコア 0 とする。
    """
    comparator = ImageComparator()

    tgt_h = tgt_img.height
    gen_h = gen_img.height
    if tgt_h == 0:
        return []

    # 境界の決定。
    if section_boundaries:
        bounds = sorted({b for b in section_boundaries if 0 < b < tgt_h})
        y_edges = [0, *bounds, tgt_h]
    else:
        n = max(1, section_count)
        y_edges = [round(tgt_h * i / n) for i in range(n + 1)]

    scores: list[float] = []
    for i in range(len(y_edges) - 1):
        y0 = y_edges[i]
        y1 = y_edges[i + 1]
        if y1 <= y0:
            continue

        tgt_crop = tgt_img.crop((0, y0, tgt_img.width, y1))

        # 生成側の同一 y 帯（重なる範囲のみ）。
        g0 = min(y0, gen_h)
        g1 = min(y1, gen_h)
        if g1 <= g0:
            # 生成側にこの帯が存在しない。
            scores.append(0.0)
            continue

        gen_crop = gen_img.crop((0, g0, gen_img.width, g1))

        tgt_bytes = _to_png_bytes(tgt_crop)
        gen_bytes = _to_png_bytes(gen_crop)
        comparison = comparator.compare(tgt_bytes, gen_bytes)
        scores.append(float(comparison["similarity"]))

    return scores


def _to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _read_optional(path: str) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# ---------------------------------------------------------------------------
# テキスト抽出 / F1
# ---------------------------------------------------------------------------

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _extract_visible_text(html_text: str) -> str:
    """HTML から可視テキストを抽出する（正規表現ベース）。

    手順:
      1. コメント除去
      2. script / style / noscript ブロックを中身ごと除去
      3. 残りのタグを除去
      4. HTML エンティティを unescape（日本語対応）
      5. 空白を全除去（文字レベル比較のため）
    """
    if not html_text:
        return ""
    text = _COMMENT_RE.sub(" ", html_text)
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    text = html_module.unescape(text)
    # 文字レベル F1 のため空白を全除去する。
    text = _WS_RE.sub("", text)
    return text


def _char_f1(candidate: str, reference: str) -> float:
    """文字レベルのマルチセット F1 を算出する（0-1）。

    日本語のように単語境界が曖昧な言語に対応するため、トークンではなく
    文字を単位とし、出現回数を考慮した重なり（マルチセット交差）で
    precision / recall を計算する。
    """
    if not candidate and not reference:
        return 1.0
    if not candidate or not reference:
        return 0.0

    from collections import Counter

    cand_counts = Counter(candidate)
    ref_counts = Counter(reference)

    # マルチセット交差の総数。
    overlap = 0
    for ch, cnt in cand_counts.items():
        if ch in ref_counts:
            overlap += min(cnt, ref_counts[ch])

    if overlap == 0:
        return 0.0

    precision = overlap / len(candidate)
    recall = overlap / len(reference)
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


# ---------------------------------------------------------------------------
# アセット被覆率
# ---------------------------------------------------------------------------

_IMG_SRC_RE = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*(['\"])(.*?)\1", re.IGNORECASE | re.DOTALL)
_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)", re.IGNORECASE)


def _asset_coverage(html_text: str, css_text: str, base_dir: Optional[str] = None) -> float:
    """ローカル相対パス参照の割合を返す（0-1）。

    - <img src> と CSS の url() を対象にする。
    - data:／外部 http(s)／既知プレースホルダホストは無効。
    - ローカル相対パス（./assets/... 等）は有効。ただし base_dir が指定された場合は
      実在チェックを行い、base_dir 起点で解決できないパスは無効とする（task_008:
      「参照先ファイルの実在チェック」。base_dir 省略時は従来どおりパス形式のみで
      判定し、既存呼び出し元との後方互換を保つ）。
    - 画像参照が 0 個なら 1.0。
    """
    refs: list[str] = []
    for m in _IMG_SRC_RE.finditer(html_text or ""):
        refs.append(m.group(2).strip())
    for m in _CSS_URL_RE.finditer(css_text or ""):
        refs.append(m.group(2).strip())

    if not refs:
        return 1.0

    valid = 0
    for ref in refs:
        if _is_local_asset(ref, base_dir=base_dir):
            valid += 1

    return valid / len(refs)


def _is_local_asset(ref: str, base_dir: Optional[str] = None) -> bool:
    """参照がローカル相対パス（有効なアセット）かどうかを判定する。

    base_dir を指定した場合、パス形式のチェックに加えて実在チェックを行う
    （task_008）。base_dir 起点で解決したファイルが存在しない場合は無効とする。
    """
    if not ref:
        return False
    r = ref.strip()
    low = r.lower()

    # data URI / blob は無効。
    if low.startswith(("data:", "blob:")):
        return False
    # プロトコル相対・絶対 URL は外部扱い。
    if low.startswith(("http://", "https://", "//")):
        return False
    # スキーム付き（mailto: 等）は無効。
    if re.match(r"^[a-z][a-z0-9+.\-]*:", low):
        return False

    # 既知プレースホルダホストが含まれる場合は無効。
    for host in _EXTERNAL_PLACEHOLDER_HOSTS:
        if host in low:
            return False

    # クエリ文字列・フラグメントを除去してファイルパスとして解決する。
    path_part = r.split("?", 1)[0].split("#", 1)[0]

    if base_dir is not None:
        resolved = os.path.join(base_dir, path_part)
        if not os.path.isfile(resolved):
            return False

    # ここまで来ればローカル相対（または絶対）パス参照とみなす。
    return True
