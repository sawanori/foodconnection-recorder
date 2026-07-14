"""
実アセット供給（task_008: gpt-image-2 生成、picsum 全廃）。

構造分析（AnalysisResult.image_regions）で検出した画像領域を元PNG（フル解像度）
から切出し、それを参照入力として Higgsfield 経由の gpt-image-2 に
image-to-image 生成させて output_dir/assets/ へ保存する。

生成に失敗した場合（CLI 不在・認証エラー・タイムアウト・非0終了・不正なJSON等）は
パイプラインを止めず、切出し画像をそのまま assets/ に保存するフォールバックへ
落ちる。ロゴ・アイコン等の識別要素は著作権リスクの観点から gpt-image-2 を使わず
切出し（または source_url 到達可能時は実DL）を優先する。

領域数が MAX_ASSETS を超える場合は面積の大きい順に採用し、残りは切出しすら
行わずスキップする（ログに記録するのみ）。
"""
import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass
from typing import Optional

from PIL import Image

from app.config import settings

from .page_spec import PageSpec
from .schemas import AnalysisResult, ImageRegion

logger = logging.getLogger(__name__)

# ロゴ・アイコン等、gpt-image-2 での再生成を避け切出し（or 実DL）を優先する種別。
_IDENTITY_KINDS = {"logo", "icon", "favicon", "brand"}

# この寸法未満の領域は小サイズとみなし、識別要素と同様に切出し優先とする
# （アイコン・ボタン装飾等はレターボックス生成の劣化リスクが大きいため）。
_SMALL_ASSET_MAX_DIMENSION = 64


@dataclass
class AssetItem:
    """1つの画像アセットを表す。

    Attributes:
        filename: assets/ 配下の相対ファイル名（例: "sec120_img1.png"）
        path: 絶対パス（output_dir/assets/filename）
        y_center: 元スクリーンショット上の領域中心 y 座標（セクション対応付け用）
        width: 領域の幅（px）
        height: 領域の高さ（px）
        kind: AnalysisResult.image_regions[].kind（例: "photo", "logo", "icon"）
        origin: "gpt-image-2"（生成成功） | "crop"（切出しフォールバック） | "download"（実DL）
    """

    filename: str
    path: str
    y_center: int
    width: int
    height: int
    kind: str
    origin: str


def _is_identity_kind(kind: str) -> bool:
    """kind がロゴ・アイコン等の識別要素かどうかを判定する。"""
    return kind.strip().lower() in _IDENTITY_KINDS


def _is_small_region(region: ImageRegion) -> bool:
    """領域が小サイズ（アイコン・装飾等）かどうかを判定する。"""
    return region.width < _SMALL_ASSET_MAX_DIMENSION or region.height < _SMALL_ASSET_MAX_DIMENSION


def _select_regions(regions: list[ImageRegion], max_assets: int) -> tuple[list[ImageRegion], list[ImageRegion]]:
    """領域数が上限を超える場合、面積の大きい順に採用領域を選ぶ。

    Returns:
        (採用された領域リスト（元の順序を維持）, スキップされた領域リスト)
    """
    if len(regions) <= max_assets:
        return list(regions), []

    indexed = list(enumerate(regions))
    indexed.sort(key=lambda item: item[1].width * item[1].height, reverse=True)
    kept_indices = {idx for idx, _ in indexed[:max_assets]}

    kept = [r for i, r in enumerate(regions) if i in kept_indices]
    skipped = [r for i, r in enumerate(regions) if i not in kept_indices]
    return kept, skipped


def _crop_region(image_path: str, region: ImageRegion) -> Image.Image:
    """元PNG（フル解像度）から領域を切出す。"""
    with Image.open(image_path) as opened:
        img: Image.Image = opened.convert("RGB") if opened.mode not in ("RGB", "RGBA") else opened
        x0 = max(0, region.x)
        y0 = max(0, region.y)
        x1 = min(img.width, region.x + region.width)
        y1 = min(img.height, region.y + region.height)
        if x1 <= x0 or y1 <= y0:
            # 不正な bbox（画像範囲外・幅/高さ0以下）はプレースホルダの1x1に落ちず、
            # 最小限の可視領域として画像全体からの1pxクロップではなく例外にする。
            raise ValueError(
                f"Invalid crop region for image size {img.size}: {region!r}"
            )
        cropped = img.crop((x0, y0, x1, y1))
        return cropped.copy()


def _build_filename(region: ImageRegion, index: int) -> str:
    """命名規約: sec{y帯}_img{M}.png"""
    section_band = (region.y // 100) * 100
    return f"sec{section_band}_img{index}.png"


def _build_gpt_image_prompt(region: ImageRegion, page_spec: Optional[PageSpec]) -> str:
    """kind と PageSpec 文脈から簡潔な image-to-image 生成プロンプトを組み立てる。"""
    base = (
        "日本の飲食店サイト用の写真素材。参照画像と同じ構図・色調・雰囲気を保ちつつ、"
        "著作権のない新しい画像として自然に描き直してください。テキストやロゴ、透かしは含めないでください。"
    )
    kind = (region.kind or "").strip().lower()
    if kind in ("photo", "hero", "food", "dish"):
        base = (
            "暖かみのある食欲をそそる料理・飲食店の写真。" + base
        )
    elif kind in ("interior", "storefront", "shop"):
        base = "落ち着いた雰囲気の飲食店の内観・外観写真。" + base
    return base


async def _run_higgsfield_generate(
    crop_path: str,
    dest_path: str,
    prompt: str,
    *,
    timeout: int,
) -> bool:
    """higgsfield CLI で1画像を image-to-image 生成し、成功したら dest_path へダウンロードする。

    Returns:
        True: 生成・保存成功。False: CLI不在・認証エラー・タイムアウト・生成失敗等
        （いずれの場合も例外を送出せず False を返す。呼び出し側で切出しフォールバックへ）。
    """
    if shutil.which("higgsfield") is None:
        logger.warning("higgsfield CLI not found on PATH; falling back to crop for %s", dest_path)
        return False

    cmd = [
        "higgsfield", "generate", "create", settings.HIGGSFIELD_MODEL_ID,
        "--prompt", prompt,
        "--image", crop_path,
        "--aspect_ratio", "1:1",
        "--quality", "low",
        "--resolution", "1k",
        "--wait", "--json",
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("higgsfield generate timed out after %ss for %s", timeout, dest_path)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            return False

        if proc.returncode != 0:
            logger.warning(
                "higgsfield generate failed (exit=%s) for %s: %s",
                proc.returncode, dest_path, stderr.decode(errors="replace")[:500],
            )
            return False

        result_url = _extract_result_url(stdout.decode(errors="replace"))
        if not result_url:
            logger.warning("higgsfield generate returned no result URL for %s", dest_path)
            return False

        return await _download_url(result_url, dest_path)

    except FileNotFoundError:
        logger.warning("higgsfield CLI not found; falling back to crop for %s", dest_path)
        return False
    except Exception as e:  # noqa: BLE001 - 生成失敗はフォールバックで吸収する
        logger.warning("higgsfield generate raised unexpected error for %s: %s", dest_path, e)
        return False


def _extract_result_url(stdout_text: str) -> Optional[str]:
    """`higgsfield generate create ... --wait --json` の出力から結果メディアURLを取り出す。

    出力はジョブオブジェクトの配列（--wait 時は終端状態の完全なオブジェクト）。
    URLらしきフィールド名を優先順位付きで探索する。
    """
    try:
        data = json.loads(stdout_text)
    except json.JSONDecodeError:
        return None

    jobs = data if isinstance(data, list) else [data]
    url_keys = ("result_url", "url", "media_url", "output_url", "image_url")

    for job in jobs:
        if not isinstance(job, dict):
            continue
        for key in url_keys:
            value = job.get(key)
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                return value
        # 一部モデルは results: [{"url": ...}] や medias: [...] 形式で返す。
        for list_key in ("results", "medias", "outputs"):
            items = job.get(list_key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, str) and item.startswith(("http://", "https://")):
                        return item
                    if isinstance(item, dict):
                        for key in url_keys:
                            value = item.get(key)
                            if isinstance(value, str) and value.startswith(("http://", "https://")):
                                return value
    return None


async def _download_url(url: str, dest_path: str, *, timeout: int = 60, max_bytes: int = 20 * 1024 * 1024) -> bool:
    """URL からファイルをダウンロードして dest_path に保存する。"""
    try:
        import httpx

        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                total = 0
                os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                with open(dest_path, "wb") as f:
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            logger.warning("Download exceeded max_bytes for %s", url)
                            return False
                        f.write(chunk)
        return os.path.exists(dest_path) and os.path.getsize(dest_path) > 0
    except Exception as e:  # noqa: BLE001 - ダウンロード失敗はフォールバックで吸収する
        logger.warning("Failed to download asset from %s: %s", url, e)
        return False


async def _try_download_logo(source_url: str, dest_path: str) -> bool:
    """source_url 到達可能時、ロゴらしき実画像を1枚DLしてみる（best-effort）。

    site_scraper.collect_image_urls() で候補URLを集め、パスに "logo" を
    含むものを優先して最初の1件をDLする。候補が無い・DL失敗の場合は
    False を返し、呼び出し側で切出しフォールバックへ委ねる。
    """
    try:
        from .site_scraper import SiteScraper

        scraper = SiteScraper()
        candidates = await scraper.collect_image_urls(source_url)
        if not candidates:
            return False

        logo_like = [c for c in candidates if "logo" in c.lower()]
        ordered = logo_like + [c for c in candidates if c not in logo_like]

        for url in ordered[:5]:  # 上位候補のみ試行（無制限リトライを避ける）
            if await scraper.download_image(url, dest_path):
                return True
        return False
    except Exception as e:  # noqa: BLE001 - best-effort; caller falls back to crop
        logger.warning("Logo download attempt failed for %s: %s", source_url, e)
        return False


async def build_assets(
    job_id: str,
    image_path: str,
    analysis: Optional[AnalysisResult],
    output_dir: str,
    page_spec: Optional[PageSpec] = None,
    source_url: Optional[str] = None,
) -> list[AssetItem]:
    """AnalysisResult.image_regions からアセットを構築する。

    Args:
        job_id: ジョブID（ログ用）
        image_path: 元スクリーンショットPNG（フル解像度）のパス
        analysis: task_003 の構造分析結果。None または image_regions が空なら空リストを返す
        output_dir: 出力ディレクトリ（assets/ サブディレクトリを作成する）
        page_spec: task_007 の PageSpec（プロンプト文脈用、オプション）
        source_url: 元サイトURL。ロゴ・アイコン種別の領域で到達可能な場合、
            site_scraper 経由の実DLを試みる（失敗時は切出しへフォールバック）。

    Returns:
        AssetItem のリスト（元の image_regions の順序を維持。スキップされた領域は含まない）
    """
    if analysis is None or not analysis.image_regions:
        logger.info("No image regions detected for job %s; skipping asset build", job_id)
        return []

    assets_dir = os.path.join(output_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)

    regions = analysis.image_regions
    kept_regions, skipped_regions = _select_regions(regions, settings.MAX_ASSETS)
    if skipped_regions:
        logger.info(
            "Job %s: %d image regions exceed MAX_ASSETS=%d; skipping smallest %d without cropping",
            job_id, len(regions), settings.MAX_ASSETS, len(skipped_regions),
        )

    use_generation = settings.ASSET_ENGINE == "gpt-image-2"

    items: list[AssetItem] = []
    for i, region in enumerate(kept_regions, start=1):
        filename = _build_filename(region, i)
        dest_path = os.path.join(assets_dir, filename)

        try:
            cropped = _crop_region(image_path, region)
        except ValueError as e:
            logger.warning("Job %s: skipping unrecroppable region %r: %s", job_id, region, e)
            continue

        identity_or_small = _is_identity_kind(region.kind) or _is_small_region(region)

        # ロゴ種別（アイコン・小サイズは対象外 — 実サイトの汎用画像取り違えリスクを
        # 避けるため kind そのものが identity のときだけ実DLを試みる）で source_url
        # が到達可能なら実DLを優先する。
        if _is_identity_kind(region.kind) and source_url:
            if await _try_download_logo(source_url, dest_path):
                items.append(
                    AssetItem(
                        filename=filename,
                        path=dest_path,
                        y_center=region.y + region.height // 2,
                        width=region.width,
                        height=region.height,
                        kind=region.kind,
                        origin="download",
                    )
                )
                continue

        origin = "crop"
        if use_generation and not identity_or_small:
            crop_tmp_path = os.path.join(assets_dir, f".ref_{filename}")
            cropped.save(crop_tmp_path, format="PNG")
            try:
                prompt = _build_gpt_image_prompt(region, page_spec)
                generated = await _run_higgsfield_generate(
                    crop_tmp_path, dest_path, prompt,
                    timeout=settings.ASSET_GENERATION_TIMEOUT,
                )
                if generated:
                    origin = "gpt-image-2"
                else:
                    cropped.save(dest_path, format="PNG")
                    origin = "crop"
            finally:
                if os.path.exists(crop_tmp_path):
                    os.remove(crop_tmp_path)
        else:
            cropped.save(dest_path, format="PNG")
            origin = "crop"

        items.append(
            AssetItem(
                filename=filename,
                path=dest_path,
                y_center=region.y + region.height // 2,
                width=region.width,
                height=region.height,
                kind=region.kind,
                origin=origin,
            )
        )

    logger.info(
        "Job %s: built %d assets (%d gpt-image-2, %d crop)",
        job_id, len(items),
        sum(1 for a in items if a.origin == "gpt-image-2"),
        sum(1 for a in items if a.origin == "crop"),
    )
    return items


def build_assets_manifest_block(assets: list[AssetItem]) -> str:
    """プロンプト注入用のアセットマニフェスト（テキストブロック）を構築する。

    generate_prompt.j2 / section_prompt_*.j2 の assets_block 変数として渡す。
    """
    if not assets:
        return ""

    lines = ["### 利用可能なアセット（assets/ 配下、相対パスで参照）"]
    for asset in assets:
        lines.append(
            f"- assets/{asset.filename}  (y中心={asset.y_center}, "
            f"幅={asset.width}, 高さ={asset.height}, 種別={asset.kind})"
        )
    return "\n".join(lines)


def filter_assets_for_section(
    assets: list[AssetItem], y_start: int, y_end: int
) -> list[AssetItem]:
    """セクションの y 範囲（画像座標系）に y_center が含まれるアセットだけを返す。

    マルチセクション生成で、各セクションプロンプトに「そのセクション近傍の
    アセットのみ」を渡すために使う（他セクション分のアセットを誤って使われる
    ことを防ぐ）。
    """
    return [a for a in assets if y_start <= a.y_center < y_end]
