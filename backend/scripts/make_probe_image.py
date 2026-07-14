#!/usr/bin/env python3
"""
視認プローブ用 合成長尺画像ジェネレーター（agent-skill task_003）。

目的（Opus レビュー H-5 への対応）:
  Claude Code が縦長スクリーンショットを「バンド分割 → 各バンドを Read」で視認する際、
  band-max-px を 1600 と 2576（= base_image_generator.py の MAX_TILE_LONG_EDGE、実測 vision
  縮小境界）のどちらに設定すべきかを、推測でなく実測で決めるための土台を作る。

  そのために「答え（ground truth）が既知の合成長尺画像」を PIL で生成する:
    - 様々なフォントサイズ（10,12,14,18,24,36 px）の既知テキスト行を縦に多数配置。
      各行に ¥38,500 等の数値と、機械照合しやすい CODE トークン（例: CODE-14-K3M）を含める。
    - 既知 hex の色パッチ（座標・サイズ付き）を配置。
  ground truth（各テキスト行の内容・yピクセル位置・フォントサイズ、各色パッチの hex・矩形）を
  JSON（既定 /tmp/probe_gt.json）に出力する。

  実測手順（このスクリプトの外、task_003 本体）:
    生成画像を band-max-px=1600 と 2576 の2条件で縦分割（40px オーバーラップ・全域被覆）し、
    人（＝Claude Code 自身）が各バンド PNG を Read して読めたテキスト・色を転記、ground truth と
    機械照合して条件×フォントサイズの読取率・色判読を集計する。

【厳守】このスクリプトは Anthropic API を一切呼ばない（messages.create / Anthropic( を書かず、
import 時にもクライアントを生成しない）。PIL/numpy（既存依存）のみを使う。`backend/app/` は無改変。

使い方（backend/ を CWD として実行）:
    venv/bin/python scripts/make_probe_image.py --out /tmp/probe.png [--height 10000] \
        [--width 1366] [--gt /tmp/probe_gt.json] \
        [--bands-1600 /tmp/bands_1600] [--bands-2576 /tmp/bands_2576]

--bands-1600 / --bands-2576 を渡すと、その条件でバンド分割 PNG も書き出す
（既定でそれぞれ /tmp/bands_1600 と /tmp/bands_2576 に出力する。--no-bands で抑止）。
"""
import argparse
import json
import os
from dataclasses import asdict, dataclass, field
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

# バンド分割のオーバーラップ px（base_image_generator.BaseImageGenerator.TILE_OVERLAP_PX に一致）。
TILE_OVERLAP_PX = 40

# 検証したいフォントサイズ（px）。小さいほど視認が難しくなるはずで、これが本プローブの核心。
FONT_SIZES = [10, 12, 14, 18, 24, 36]

# 各フォントサイズ行に埋め込む既知トークン。CODE-<size>-<3文字> は機械照合しやすいよう
# 紛らわしい文字（0/O, 1/I/L）を避けた英数字で構成する。
LINE_TOKENS = {
    10: "K3M",
    12: "P7Q",
    14: "R4T",
    18: "W9X",
    24: "H2N",
    36: "B6V",
}

# 各フォントサイズ行に埋め込む既知の金額（¥ + カンマ区切り）。読取率の数値検証に使う。
LINE_PRICES = {
    10: "¥38,500",
    12: "¥12,800",
    14: "¥5,940",
    18: "¥26,400",
    24: "¥3,300",
    36: "¥99,000",
}

# 既知 hex の色パッチ。視認で色を判読できるか（ΔE 的な近さ）を測るために配置する。
# (name, hex) の順。RGB は hex から算出する。
PATCH_COLORS = [
    ("crimson", "#DC143C"),
    ("teal", "#008080"),
    ("goldenrod", "#DAA520"),
    ("royalblue", "#4169E1"),
    ("forestgreen", "#228B22"),
    ("darkorange", "#FF8C00"),
]

# フォント探索候補（先頭から最初に load できたものを使う）。matplotlib 同梱 DejaVuSans は
# venv（numpy/matplotlib 依存）に必ず存在し、¥・数値・ラテンをすべて描画できることを確認済み。
_FONT_CANDIDATES = [
    os.path.join(
        os.path.dirname(os.__file__),
        "site-packages",
        "matplotlib",
        "mpl-data",
        "fonts",
        "ttf",
        "DejaVuSans.ttf",
    ),
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


@dataclass
class TextLineGT:
    """1 テキスト行の ground truth。"""

    row_id: str  # 例: "L14-002"
    font_size: int
    text: str  # 描画した完全な文字列
    token: str  # CODE-<size>-<3文字> のトークン部（照合用）
    price: str  # ¥xxx,xxx
    x: int
    y_top: int  # 描画 y（テキスト上端）
    y_bottom: int


@dataclass
class ColorPatchGT:
    """1 色パッチの ground truth。"""

    patch_id: str
    name: str
    hex: str
    rgb: Tuple[int, int, int]
    x: int
    y: int
    w: int
    h: int


@dataclass
class ProbeGT:
    """合成画像全体の ground truth。"""

    image_path: str
    width: int
    height: int
    font_path: str
    tile_overlap_px: int
    text_lines: List[TextLineGT] = field(default_factory=list)
    color_patches: List[ColorPatchGT] = field(default_factory=list)


def _hex_to_rgb(hex_str: str) -> Tuple[int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _resolve_font_path() -> str:
    for cand in _FONT_CANDIDATES:
        if os.path.isfile(cand):
            try:
                ImageFont.truetype(cand, 24)
                return cand
            except OSError:
                continue
    raise RuntimeError(
        "描画可能な TrueType フォントが見つかりません（候補: "
        + ", ".join(_FONT_CANDIDATES)
        + "）。プローブは実フォントでの描画が必須です。"
    )


def _tile_boundaries(height: int, num_tiles: int, overlap: int) -> List[Tuple[int, int]]:
    """base_image_generator.BaseImageGenerator._tile_boundaries と同一の分割ロジック。

    - 各タイルは前後 overlap px ずつ隣接タイルと重なる（端タイルは外側に重ならない）。
    - 和集合は 0..height を隙間なくカバーする。
    """
    base = height / num_tiles
    boundaries: List[Tuple[int, int]] = []
    for i in range(num_tiles):
        core_start = int(round(i * base))
        core_end = int(round((i + 1) * base)) if i < num_tiles - 1 else height
        y_start = max(0, core_start - (overlap if i > 0 else 0))
        y_end = min(height, core_end + (overlap if i < num_tiles - 1 else 0))
        boundaries.append((y_start, y_end))
    return boundaries


def split_into_bands(height: int, band_max_px: int, overlap: int = TILE_OVERLAP_PX) -> List[Tuple[int, int]]:
    """band_max_px を長辺上限として height を縦分割し (y_start, y_end) のリストを返す。

    encode_image_as_tiles と同様、ceil(height/band_max_px) をタイル数の初期値とし、
    _tile_boundaries で等間隔・overlap 付き・全域被覆の境界を得る。
    """
    num_tiles = max(1, -(-height // band_max_px))  # ceil
    return _tile_boundaries(height, num_tiles, overlap)


def build_probe_image(width: int, height: int) -> Tuple[Image.Image, ProbeGT, str]:
    """既知内容の合成長尺画像と ground truth を生成する。"""
    font_path = _resolve_font_path()
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    gt = ProbeGT(
        image_path="",
        width=width,
        height=height,
        font_path=font_path,
        tile_overlap_px=TILE_OVERLAP_PX,
    )

    fonts = {sz: ImageFont.truetype(font_path, sz) for sz in FONT_SIZES}

    margin_x = 24
    y = 24
    line_gap = 18  # 行間の余白（各行はフォント高 + この余白）
    section_gap = 40  # 色パッチ帯などブロック間の余白

    # ---- テキスト行を、フォントサイズを循環させながら縦に敷き詰める ----
    # 各サイズごとに連番を振り、CODE-<size>-<token> と ¥price を含む一意な行を作る。
    per_size_counter = {sz: 0 for sz in FONT_SIZES}
    # 画像下端まで、色パッチ帯を挟みつつテキスト行を積む。
    next_patch_y = 900  # 最初の色パッチ帯を置く目標 y
    patch_counter = 0

    while y < height - 60:
        # 色パッチ帯を一定間隔で挿入する。
        if y >= next_patch_y:
            patch_h = 80
            patch_w = 180
            gap = 20
            px = margin_x
            row_patches: List[ColorPatchGT] = []
            for name, hexv in PATCH_COLORS:
                if px + patch_w > width - margin_x:
                    break
                rgb = _hex_to_rgb(hexv)
                draw.rectangle([px, y, px + patch_w, y + patch_h], fill=rgb)
                patch_counter += 1
                pid = f"C{patch_counter:03d}"
                # パッチIDを小さく白/黒で刻印（読み手が座標を照合できるよう）。
                label_fill = (0, 0, 0) if sum(rgb) > 384 else (255, 255, 255)
                draw.text((px + 6, y + 6), pid, font=fonts[14], fill=label_fill)
                row_patches.append(
                    ColorPatchGT(
                        patch_id=pid,
                        name=name,
                        hex=hexv.upper(),
                        rgb=rgb,
                        x=px,
                        y=y,
                        w=patch_w,
                        h=patch_h,
                    )
                )
                px += patch_w + gap
            gt.color_patches.extend(row_patches)
            y += patch_h + section_gap
            next_patch_y = y + 900  # 次の帯までの間隔
            continue

        for sz in FONT_SIZES:
            if y >= height - 60:
                break
            per_size_counter[sz] += 1
            idx = per_size_counter[sz]
            token = LINE_TOKENS[sz]
            price = LINE_PRICES[sz]
            code = f"CODE-{sz}-{token}"
            text = f"[{code}] row {idx:03d} size={sz}px price={price} quick brown fox jumps"
            font = fonts[sz]
            bbox = draw.textbbox((margin_x, y), text, font=font)
            line_h = bbox[3] - bbox[1]
            draw.text((margin_x, y), text, font=font, fill=(17, 17, 17))
            gt.text_lines.append(
                TextLineGT(
                    row_id=f"L{sz}-{idx:03d}",
                    font_size=sz,
                    text=text,
                    token=code,
                    price=price,
                    x=margin_x,
                    y_top=y,
                    y_bottom=y + max(line_h, sz),
                )
            )
            y += max(line_h, sz) + line_gap

    return img, gt, font_path


def _save_bands(img: Image.Image, band_max_px: int, out_dir: str) -> List[dict]:
    """band_max_px 条件でバンド分割し PNG を out_dir に保存、メタを返す。"""
    os.makedirs(out_dir, exist_ok=True)
    width, height = img.size
    bands = split_into_bands(height, band_max_px, TILE_OVERLAP_PX)
    meta: List[dict] = []
    for i, (y0, y1) in enumerate(bands):
        crop = img.crop((0, y0, width, y1))
        fname = f"band_{i:02d}.png"
        fpath = os.path.join(out_dir, fname)
        crop.save(fpath, format="PNG")
        meta.append(
            {
                "index": i,
                "file": fpath,
                "y_start": y0,
                "y_end": y1,
                "long_edge": max(width, y1 - y0),
            }
        )
    # 全域被覆の検証（隙間・逆転がないこと）。
    covered_ok = bands[0][0] == 0 and bands[-1][1] == height
    for a, b in zip(bands, bands[1:]):
        if b[0] > a[1]:
            covered_ok = False
    manifest = {
        "band_max_px": band_max_px,
        "num_bands": len(bands),
        "full_coverage": covered_ok,
        "bands": meta,
    }
    with open(os.path.join(out_dir, "_bands_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    return meta


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="視認プローブ用 合成長尺画像＋GT 生成（Anthropic 非呼出）")
    parser.add_argument("--out", required=True, help="合成画像の出力 PNG パス（例 /tmp/probe.png）")
    parser.add_argument("--height", type=int, default=10000, help="画像高さ px（既定 10000）")
    parser.add_argument("--width", type=int, default=1366, help="画像幅 px（既定 1366）")
    parser.add_argument("--gt", default="/tmp/probe_gt.json", help="ground truth JSON 出力パス")
    parser.add_argument("--bands-1600", default="/tmp/bands_1600", help="band-max-px=1600 のバンド出力 dir")
    parser.add_argument("--bands-2576", default="/tmp/bands_2576", help="band-max-px=2576 のバンド出力 dir")
    parser.add_argument("--no-bands", action="store_true", help="バンド分割 PNG を書き出さない")
    args = parser.parse_args(argv)

    img, gt, font_path = build_probe_image(args.width, args.height)

    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    img.save(args.out, format="PNG")
    gt.image_path = os.path.abspath(args.out)

    with open(args.gt, "w", encoding="utf-8") as f:
        json.dump(asdict(gt), f, ensure_ascii=False, indent=2)

    result = {
        "image": gt.image_path,
        "size": [gt.width, gt.height],
        "font_path": font_path,
        "text_lines": len(gt.text_lines),
        "color_patches": len(gt.color_patches),
        "gt_json": os.path.abspath(args.gt),
        "font_sizes": FONT_SIZES,
    }

    if not args.no_bands:
        b1600 = _save_bands(img, 1600, args.bands_1600)
        b2576 = _save_bands(img, 2576, args.bands_2576)
        result["bands_1600"] = {"dir": os.path.abspath(args.bands_1600), "num": len(b1600)}
        result["bands_2576"] = {"dir": os.path.abspath(args.bands_2576), "num": len(b2576)}

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
