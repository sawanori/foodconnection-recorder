#!/usr/bin/env python3
"""決定的プレップ CLI（agent-skill task_004）: manifest スキーマ確定。

入力フォルダ（`target_screenshot.png` 必須、`source.html` 任意）から、Claude Code
スキル（task_005）が視認・執筆の起点にする3成果物を**決定的に**生成する。

  1. `_spec.md`: `source.html` があれば `page_spec.build_page_spec` でテキスト
     インベントリ（全件）・見出し・色・フォントを抽出し `PageSpec.to_prompt_block()`
     で整形する。`source.html` が無ければ「GTなし」を明記した最小の spec を書く。
  2. `_bands/band_NN.png`: target を `base_image_generator.BaseImageGenerator.
     _tile_boundaries` と同一ロジック（`--band-max-px` 上限・40px オーバーラップ・
     全域被覆）で縦分割する。既定の band-max-px=2576 は視認プローブ
     （docs/plan/agent-skill/viewing-probe.md）が実測で決定した値
     （`MAX_TILE_LONG_EDGE` と一致させ、ハーネスのタイル境界とスキルのバンドを揃える）。
  3. `_manifest.json`: スキーマ確定。version・target(絶対パス/幅/高さ)・bands[]・
     image_regions（初期空・スキルが視認して記入する）・allowed_assets・
     source_html の有無・page_spec_summary を持つ。

`--assets` は既定 `crop`（Higgsfield 非呼出=外部費ゼロ）。`--assets gpt-image-2` を
明示指定したときだけ `assets.build_assets` を呼ぶ。この時点では manifest の
image_regions は常に空（スキルが後で埋める）なので、build_assets は
`AnalysisResult.image_regions` 相当が無く即座に空リストを返す（呼び出し配線の
確立のみが本タスクの範囲。実際のアセット生成は image_regions 供給後にスキルが
必要なら別途行う）。`--assets none` は allowed_assets を空にするだけで何も生成しない。

【厳守】このCLIは Anthropic API を一切呼ばない。Anthropic クライアント生成や
メッセージ生成 API 呼び出しのコードを書かず、import 時にもクライアントは生成されない
（page_spec / assets はいずれも Anthropic を直接 import しない純粋な HTML/画像処理）。

使い方（backend/ を CWD として実行）:
    venv/bin/python scripts/replicate_prep.py \
        --folder <入力フォルダ> --out <出力dir> \
        [--band-max-px 2576] [--assets crop|gpt-image-2|none]

`backend/app/` は無改変（import して使うだけ）。
"""
import argparse
import asyncio
import json
import os
import sys
from typing import Optional

# backend/ を import ルートに追加（scripts/ から app.* を解決するため）。
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from PIL import Image  # noqa: E402  (既存依存)

# NOTE: page_spec / assets は import しても Anthropic クライアントを構築しない
# （replicate_eval.py と同じ理由。assets.py は analysis.py を呼ばず AsyncAnthropic を
#  import しない）。
from app.services.replicator.page_spec import PageSpec, build_page_spec  # noqa: E402

_MANIFEST_VERSION = 1

# 視認プローブ（docs/plan/agent-skill/viewing-probe.md）が実測で決定した band-max-px。
# base_image_generator.BaseImageGenerator.TILE_OVERLAP_PX / settings.MAX_TILE_LONG_EDGE
# と一致させ、ハーネスのタイル境界とスキルのバンドを揃える。
DEFAULT_BAND_MAX_PX = 2576
BAND_OVERLAP_PX = 40

_ASSET_MODES = ("crop", "gpt-image-2", "none")


# ---------------------------------------------------------------------------
# バンド分割（base_image_generator._tile_boundaries と同一ロジック・純関数）
# ---------------------------------------------------------------------------


def compute_band_boundaries(height: int, band_max_px: int, overlap: int = BAND_OVERLAP_PX) -> list[tuple[int, int]]:
    """画像高さを band_max_px 以下の長辺に収まる本数へ等分割した (y_start, y_end) を返す。

    `BaseImageGenerator._tile_boundaries` と同一の等間隔分割（前後 overlap px ずつ
    隣接バンドと重なる。端バンドは外側に重ならない。和集合は 0..height を隙間なく
    被覆する）。band_max_px はコア高さ（overlap を含まない範囲）の上限として扱う
    （`encode_image_as_tiles` の実挙動と同じく、overlap は上限計算の外側で付与）。
    """
    if height <= 0:
        return []
    num_bands = max(1, -(-height // band_max_px))  # ceil(height / band_max_px)

    base = height / num_bands
    boundaries: list[tuple[int, int]] = []
    for i in range(num_bands):
        core_start = int(round(i * base))
        core_end = int(round((i + 1) * base)) if i < num_bands - 1 else height
        y_start = max(0, core_start - (overlap if i > 0 else 0))
        y_end = min(height, core_end + (overlap if i < num_bands - 1 else 0))
        boundaries.append((y_start, y_end))
    return boundaries


def write_bands(target_img: Image.Image, out_bands_dir: str, band_max_px: int) -> list[dict]:
    """target_img を band_max_px 上限でバンド分割し `_bands/band_NN.png` に書き出す。

    Returns:
        [{"file": "_bands/band_00.png", "y_start": int, "y_end": int}, ...]（上から順）
    """
    os.makedirs(out_bands_dir, exist_ok=True)
    width, height = target_img.width, target_img.height
    boundaries = compute_band_boundaries(height, band_max_px)

    bands: list[dict] = []
    for i, (y_start, y_end) in enumerate(boundaries):
        band_img = target_img.crop((0, y_start, width, y_end))
        filename = f"band_{i:02d}.png"
        band_img.save(os.path.join(out_bands_dir, filename), format="PNG")
        bands.append(
            {
                "file": os.path.join(os.path.basename(out_bands_dir), filename),
                "y_start": y_start,
                "y_end": y_end,
            }
        )
    return bands


# ---------------------------------------------------------------------------
# _spec.md（PageSpec.to_prompt_block を活用）
# ---------------------------------------------------------------------------


def build_spec_markdown(page_spec: Optional[PageSpec], *, source_html_present: bool) -> str:
    """PageSpec から _spec.md の本文を組み立てる。

    source_html が無ければ「GTなし」を明記し、視認（バンド）主体で進める旨を記す
    （viewing-probe.md §6 の申し送り: テキストは PageSpec を正典とし、無ければ視認に
    頼る）。
    """
    lines: list[str] = ["# PageSpec（agent-skill task_004 決定的プレップ）", ""]
    if page_spec is None:
        lines.append("**source.html なし（GTケースではない）。**")
        lines.append(
            "テキスト内容は `_bands/` の視認で拾うこと。写経漏れに注意し、"
            "読み取れない小テキストは無理に埋めず不明と記録すること。"
        )
        return "\n".join(lines) + "\n"

    lines.append(f"source_html: {'あり' if source_html_present else 'なし'}")
    lines.append("")
    lines.append(page_spec.to_prompt_block())
    return "\n".join(lines) + "\n"


def _page_spec_summary(page_spec: Optional[PageSpec]) -> dict:
    """manifest 埋め込み用の PageSpec 要約（件数のみ。全文は _spec.md 側）。"""
    if page_spec is None:
        return {
            "text_inventory_count": 0,
            "headings_count": 0,
            "links_count": 0,
            "image_urls_count": 0,
            "fonts": [],
        }
    return {
        "text_inventory_count": len(page_spec.text_inventory),
        "headings_count": len(page_spec.headings),
        "links_count": len(page_spec.links),
        "image_urls_count": len(page_spec.image_urls),
        "fonts": list(page_spec.fonts),
    }


# ---------------------------------------------------------------------------
# アセット（--assets gpt-image-2 の時のみ build_assets を呼ぶ）
# ---------------------------------------------------------------------------


async def _maybe_build_assets(
    *,
    asset_mode: str,
    target_path: str,
    out_dir: str,
    page_spec: Optional[PageSpec],
) -> list[str]:
    """--assets gpt-image-2 の時だけ build_assets を呼ぶ。

    manifest の image_regions は常に初期空のため、AnalysisResult 相当が無く
    build_assets は即座に空リストを返す（呼び出し配線の確立が本タスクの範囲。
    Higgsfield は image_regions が無ければ一切呼ばれない）。crop/none では
    build_assets 自体を呼ばない（外部費ゼロを構造的に保証）。

    Returns:
        allowed_assets（生成された AssetItem のファイル名一覧。空なら []）
    """
    if asset_mode != "gpt-image-2":
        return []

    from app.services.replicator.assets import build_assets

    items = await build_assets(
        job_id="replicate_prep",
        image_path=target_path,
        analysis=None,
        output_dir=out_dir,
        page_spec=page_spec,
        source_url=None,
    )
    return [item.filename for item in items]


# ---------------------------------------------------------------------------
# manifest 組み立て
# ---------------------------------------------------------------------------


def build_manifest(
    *,
    target_path: str,
    target_width: int,
    target_height: int,
    bands: list[dict],
    allowed_assets: list[str],
    source_html_present: bool,
    page_spec: Optional[PageSpec],
) -> dict:
    """_manifest.json のスキーマを確定して返す（image_regions は初期空）。"""
    return {
        "version": _MANIFEST_VERSION,
        "target": {
            "path": os.path.abspath(target_path),
            "width": target_width,
            "height": target_height,
        },
        "bands": bands,
        "image_regions": [],
        "allowed_assets": allowed_assets,
        "source_html": source_html_present,
        "page_spec_summary": _page_spec_summary(page_spec),
    }


# ---------------------------------------------------------------------------
# メイン処理
# ---------------------------------------------------------------------------


async def run_prep(
    *,
    folder: str,
    out: str,
    band_max_px: int,
    asset_mode: str,
) -> dict:
    """入力フォルダから _spec.md / _bands/ / _manifest.json を生成する。"""
    target_path = os.path.join(folder, "target_screenshot.png")
    if not os.path.isfile(target_path):
        raise FileNotFoundError(f"target_screenshot.png が見つかりません: {target_path}")

    source_html_path = os.path.join(folder, "source.html")
    source_html_present = os.path.isfile(source_html_path)

    page_spec: Optional[PageSpec] = None
    if source_html_present:
        with open(source_html_path, encoding="utf-8", errors="replace") as f:
            html_content = f.read()
        page_spec = build_page_spec(html_content)

    os.makedirs(out, exist_ok=True)

    with Image.open(target_path) as im:
        target_img = im.convert("RGB")
        target_width, target_height = target_img.width, target_img.height

        bands_dir = os.path.join(out, "_bands")
        bands = write_bands(target_img, bands_dir, band_max_px)

    spec_md = build_spec_markdown(page_spec, source_html_present=source_html_present)
    spec_path = os.path.join(out, "_spec.md")
    with open(spec_path, "w", encoding="utf-8") as f:
        f.write(spec_md)

    allowed_assets = await _maybe_build_assets(
        asset_mode=asset_mode,
        target_path=target_path,
        out_dir=out,
        page_spec=page_spec,
    )

    manifest = build_manifest(
        target_path=target_path,
        target_width=target_width,
        target_height=target_height,
        bands=bands,
        allowed_assets=allowed_assets,
        source_html_present=source_html_present,
        page_spec=page_spec,
    )
    manifest_path = os.path.join(out, "_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    return {
        "out": os.path.abspath(out),
        "spec_md": os.path.abspath(spec_path),
        "bands_dir": os.path.abspath(bands_dir),
        "manifest": os.path.abspath(manifest_path),
        "band_count": len(bands),
        "source_html": source_html_present,
        "asset_mode": asset_mode,
        "allowed_assets": allowed_assets,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="決定的プレップ CLI（PageSpec→_spec.md、バンド分割→_bands/、manifest確定）。Anthropic 非呼出。",
    )
    parser.add_argument("--folder", required=True, help="入力フォルダ（target_screenshot.png 必須、source.html 任意）")
    parser.add_argument("--out", required=True, help="出力先ディレクトリ")
    parser.add_argument(
        "--band-max-px",
        type=int,
        default=DEFAULT_BAND_MAX_PX,
        help=f"1バンドの長辺上限px（既定={DEFAULT_BAND_MAX_PX}、視認プローブが実測決定）",
    )
    parser.add_argument(
        "--assets",
        choices=_ASSET_MODES,
        default="crop",
        help="crop(既定・外部費ゼロ) | gpt-image-2(Higgsfield呼出) | none(何も生成しない)",
    )
    args = parser.parse_args(argv)

    folder = os.path.abspath(args.folder)
    out = os.path.abspath(args.out)

    result = asyncio.run(
        run_prep(folder=folder, out=out, band_max_px=args.band_max_px, asset_mode=args.assets)
    )

    print("=== replicate_prep ===", file=sys.stderr)
    print(f"out:          {result['out']}", file=sys.stderr)
    print(f"spec_md:      {result['spec_md']}", file=sys.stderr)
    print(f"bands_dir:    {result['bands_dir']} ({result['band_count']} bands)", file=sys.stderr)
    print(f"manifest:     {result['manifest']}", file=sys.stderr)
    print(f"source_html:  {result['source_html']}", file=sys.stderr)
    print(f"asset_mode:   {result['asset_mode']} (allowed_assets={result['allowed_assets']})", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
