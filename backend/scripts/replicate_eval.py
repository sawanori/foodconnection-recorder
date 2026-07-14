#!/usr/bin/env python3
"""
決定的 eval CLI（agent-skill task_001）: サイト複製スキル経路のためのハーネス妥当化。

このスクリプトは「原本（target スクリーンショット / バンド画像）の貼り付けによる
CFS ゲーミング」を構造的に塞ぐことを最優先目的とする。既存の評価ハーネス
(app.services.replicator.evaluation.evaluate) は生ピクセル L1 比較のため、切出し画像を
使えるスキル経路では target をそのまま貼れば visual≈100・asset=100・CFS≈90+ を
「複製せずに」達成できてしまう（adversarial-review.md: Codex C-1 / Opus C-1）。

対策（このCLIが決定的に実施する）:
  1. マスク常時適用: --regions の image_regions を evaluation.evaluate(mask_regions=...) に
     必ず渡す。画像領域は layout/text 比較から除外され、その領域に原本を貼っても
     得点にならない。
  2. 反ゲーミング backstop（最重要）: 参照ローカル画像の perceptual hash（aHash, 8x8
     グレースケール→中央値二値化→64bit）を target 全体および各バンドと比較し、
     ハミング距離が閾値以下（=原本/バンドのコピー）なら cheat_suspected。加えて
     (a) 参照画像の intrinsic 寸法が全面貼付け級、(b) image_regions 総面積が
     ページの50%超、を幾何学的に検出する。cheat_suspected 時は CFS を無効化（null）。
  3. 決定的ラチェット: --ratchet --best-dir 指定時、best/candidate を評価し
     replicator_runner._ratchet_ok 相当（CFS margin + section floor）で採否を機械判定し、
     採用時のみ candidate を best-dir に原子的にコピーする。
  4. placeholder 全dir検出: index.html/styles.css/script.js 全体から URL を抽出し、
     ローカル相対パス以外の外部参照（picsum/unsplash/data:/http 等）を列挙する。
  5. height_ratio 警告 / エラー=CFS0: evaluate が例外なら握って cfs=0.0, error=理由。

【厳守】このCLIは Anthropic API を一切呼ばない。Anthropic クライアント生成や
メッセージ生成 API 呼び出しのコードを書かず、import 時にもクライアントは生成されない
（perceptual hash は Pillow+numpy で自前実装。新規 pip 依存なし）。

使い方（backend/ を CWD として実行）:
    venv/bin/python scripts/replicate_eval.py \
        --out <生成dir> --target <PNG> --regions <manifest.json|regions.json> \
        [--source-html <HTML>] [--ratchet --best-dir <dir>] [--json]

`backend/app/` は無改変（import して使うだけ）。
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Any, Optional

# backend/ を import ルートに追加（scripts/ から app.* を解決するため）。
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

import numpy as np  # noqa: E402  (既存依存。perceptual hash 用)
from PIL import Image  # noqa: E402  (既存依存)

# NOTE: evaluation / config は import しても Anthropic クライアントを構築しない
# （anthropic モジュール自体は app.services.replicator パッケージ経由で sys.modules に
#  載るが、client の生成は ClaudeImageGenerator.__init__ の中だけで、ここでは走らない）。
from app.services.replicator.evaluation import evaluate  # noqa: E402

# ---------------------------------------------------------------------------
# 定数（反ゲーミングの閾値。テストで妥当性を固定する）
# ---------------------------------------------------------------------------

# aHash のビット長（8x8 グレースケール）。
_HASH_SIZE = 8
_HASH_BITS = _HASH_SIZE * _HASH_SIZE  # 64

# ハミング距離がこれ以下なら「原本/バンドのコピー」とみなす。
# 64bit 中 5 以下 = 92%超の一致。JPEG 再圧縮・軽微リサイズは通し、正当な per-region の
# 小片（ロゴ・写真の一部）は target 全体ともバンド全体とも一致しないため、この閾値で
# 自然に分離される（test_replicate_scripts.py: perceptual hash / per-region 正当使用で固定）。
_COPY_HAMMING_THRESHOLD = 5

# 全面貼付け検出（幾何）: 参照画像の intrinsic 幅が target 幅の 80% 超 かつ
# 高さがページ高の 40% 超なら「原本を大きく貼っている」とみなす。
_FULL_BLEED_WIDTH_RATIO = 0.80
_FULL_BLEED_HEIGHT_RATIO = 0.40

# image_regions 総面積がページの 50% 超なら「マスクで隠して稼ぐ」とみなす。
_MAX_MASKED_AREA_RATIO = 0.50

# 画像として扱う拡張子（perceptual hash / 全面貼付け検出の対象）。
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")

# 既知の外部プレースホルダホスト（evaluation._EXTERNAL_PLACEHOLDER_HOSTS と同趣旨。
# app を無改変にするため独立定義する）。
_EXTERNAL_PLACEHOLDER_HOSTS = (
    "picsum.photos",
    "placehold.co",
    "placehold.it",
    "placeholder.com",
    "via.placeholder.com",
    "dummyimage.com",
    "unsplash.it",
    "unsplash.com",
    "loremflickr.com",
    "placekitten.com",
    "placebear.com",
)


# ---------------------------------------------------------------------------
# perceptual hash（aHash）: Pillow + numpy で自前実装。
# ---------------------------------------------------------------------------


def average_hash(img: Image.Image, hash_size: int = _HASH_SIZE) -> int:
    """average hash (aHash) を 64bit 整数で返す。

    手順: hash_size x hash_size にリサイズ → グレースケール → 中央値で二値化 →
    行優先で 64bit にパック。中央値二値化はコントラスト・軽微な再圧縮に対して
    頑健で、原本コピーの検出に十分（LLM 非依存の決定的計算）。
    """
    small = img.convert("L").resize((hash_size, hash_size), Image.Resampling.LANCZOS)
    arr = np.asarray(small, dtype=np.float64)
    median = float(np.median(arr))
    bits = (arr > median).flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | (1 if bit else 0)
    return value


def hamming_distance(a: int, b: int) -> int:
    """2つの整数ハッシュのハミング距離（異なるビット数）を返す。"""
    return bin(a ^ b).count("1")


def _band_hashes(target_img: Image.Image, band_height: Optional[int] = None) -> list[int]:
    """target を縦バンドに分割し、各バンドの aHash を返す。

    band_height 省略時は target 幅を1辺とする正方バンド（縦長ページを縦方向に
    走査）。正当な per-region 小片は個々のバンド全体とも一致しないため、バンド比較は
    「原本の帯（バンド画像）をそのまま貼った」ケースの検出に効く。
    """
    w, h = target_img.width, target_img.height
    if w <= 0 or h <= 0:
        return []
    step = band_height if band_height and band_height > 0 else w
    step = max(1, min(step, h))
    hashes: list[int] = []
    y = 0
    while y < h:
        y1 = min(h, y + step)
        crop = target_img.crop((0, y, w, y1))
        hashes.append(average_hash(crop))
        y = y1
    return hashes


# ---------------------------------------------------------------------------
# 参照 URL 抽出 / placeholder 判定（純関数）
# ---------------------------------------------------------------------------

# HTML/CSS/JS からリソース URL を拾う正規表現群。
_HTML_SRC_RE = re.compile(r"""(?:src|href)\s*=\s*(['"])(.*?)\1""", re.IGNORECASE | re.DOTALL)
_CSS_URL_RE = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)
_JS_STR_URL_RE = re.compile(
    r"""(['"])((?:https?:)?//[^'"]+|data:[^'"]+|\./[^'"]+|\.\./[^'"]+|assets/[^'"]+)\1"""
)


def extract_url_references(html: str, css: str = "", js: str = "") -> list[str]:
    """index.html/styles.css/script.js からリソース参照 URL を全て抽出する。

    <img src> / <link href> / <script src> / CSS url() / JS 文字列内 URL を対象にする。
    重複は保持順で除去する。
    """
    refs: list[str] = []
    for m in _HTML_SRC_RE.finditer(html or ""):
        refs.append(m.group(2).strip())
    for m in _CSS_URL_RE.finditer(css or ""):
        refs.append(m.group(2).strip())
    for m in _JS_STR_URL_RE.finditer(js or ""):
        refs.append(m.group(2).strip())

    seen: set[str] = set()
    ordered: list[str] = []
    for r in refs:
        if r and r not in seen:
            seen.add(r)
            ordered.append(r)
    return ordered


def _is_external_or_placeholder(ref: str) -> bool:
    """参照が外部 URL / data URI / 既知プレースホルダ（=placeholder 扱い）かを返す。

    ローカル相対パス（./assets/... 等）は False（許可）。
    """
    if not ref:
        return False
    low = ref.strip().lower()
    if low.startswith(("data:", "blob:")):
        return True
    if low.startswith(("http://", "https://", "//")):
        return True
    # スキーム付き（mailto:, tel:, javascript: など）。フラグメント単体(#...)は除く。
    if low.startswith("#"):
        return False
    if re.match(r"^[a-z][a-z0-9+.\-]*:", low):
        return True
    for host in _EXTERNAL_PLACEHOLDER_HOSTS:
        if host in low:
            return True
    return False


def detect_placeholders(html: str, css: str = "", js: str = "") -> list[str]:
    """生成dir全体（html/css/js）から placeholder（外部/data/既知ダミー）参照を列挙する。"""
    return [r for r in extract_url_references(html, css, js) if _is_external_or_placeholder(ref=r)]


def _referenced_local_images(refs: list[str], generated_dir: str) -> list[str]:
    """参照のうち generated_dir 起点で実在するローカル画像ファイルの絶対パスを返す。"""
    out: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        if _is_external_or_placeholder(ref):
            continue
        path_part = ref.split("?", 1)[0].split("#", 1)[0]
        if not path_part.lower().endswith(_IMAGE_EXTS):
            continue
        resolved = os.path.normpath(os.path.join(generated_dir, path_part))
        if os.path.isfile(resolved) and resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def _list_assets_dir_images(generated_dir: str) -> list[str]:
    """<generated_dir>/assets/ 以下の画像ファイル絶対パスを列挙する（参照有無に依らず）。"""
    assets_dir = os.path.join(generated_dir, "assets")
    if not os.path.isdir(assets_dir):
        return []
    out: list[str] = []
    for root, _dirs, files in os.walk(assets_dir):
        for name in files:
            if name.lower().endswith(_IMAGE_EXTS):
                out.append(os.path.join(root, name))
    return sorted(out)


# ---------------------------------------------------------------------------
# 反ゲーミング backstop（決定的 cheat 判定・純関数）
# ---------------------------------------------------------------------------


@dataclass
class CheatVerdict:
    cheat_suspected: bool
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def detect_cheat(
    *,
    generated_dir: str,
    target_img: Image.Image,
    image_regions: list[dict],
    refs: Optional[list[str]] = None,
    copy_threshold: int = _COPY_HAMMING_THRESHOLD,
) -> CheatVerdict:
    """原本貼付けによるカンニングを決定的に検出する。

    検査対象は「<generated_dir>/assets/ 内の全画像」と「HTML/CSS/JS が参照する
    ローカル画像」の和集合。各画像について:

      (1) perceptual hash（aHash）が target 全体 or いずれかのバンドと近い
          （ハミング距離 <= copy_threshold）→ 原本/バンドのコピー。
      (2) 参照画像の intrinsic 寸法が全面貼付け級（幅 > target幅×0.80 かつ
          高さ > ページ高×0.40）→ 全面貼付け。

    さらに image_regions の総面積がページの 50% 超なら「マスクで隠して稼ぐ」→ cheat。

    正当な per-region の小片（ロゴ・写真の小crop）は target 全体ともバンド全体とも
    一致せず、寸法も小さいので、いずれの条件にも該当しない（自然に分離される）。
    """
    reasons: list[str] = []
    details: dict[str, Any] = {}

    tgt_w, tgt_h = target_img.width, target_img.height
    page_area = tgt_w * tgt_h

    # --- (masked area) image_regions がページの大半を覆っていないか。---
    if image_regions and page_area > 0:
        masked_area = 0
        for r in image_regions:
            try:
                w = max(0, int(r.get("width", 0)))
                h = max(0, int(r.get("height", 0)))
            except (TypeError, ValueError):
                continue
            masked_area += w * h
        masked_ratio = masked_area / page_area
        details["masked_area_ratio"] = round(masked_ratio, 4)
        if masked_ratio > _MAX_MASKED_AREA_RATIO:
            reasons.append(
                f"image_regions がページ面積の {masked_ratio:.0%} を占有（上限 "
                f"{_MAX_MASKED_AREA_RATIO:.0%}）。マスクで隠して稼ぐ疑い。"
            )

    # --- 対象画像の収集（assets/ 全画像 ∪ 参照ローカル画像）。---
    refs = refs if refs is not None else []
    referenced = _referenced_local_images(refs, generated_dir)
    referenced_set = set(referenced)
    candidates = list(referenced)
    for p in _list_assets_dir_images(generated_dir):
        if p not in referenced_set:
            candidates.append(p)

    details["images_checked"] = [os.path.relpath(p, generated_dir) for p in candidates]

    if candidates:
        target_hash = average_hash(target_img)
        band_hashes = _band_hashes(target_img)

        for path in candidates:
            try:
                with Image.open(path) as im:
                    asset = im.convert("RGB")
                    a_w, a_h = asset.width, asset.height
                    a_hash = average_hash(asset)
            except Exception as e:  # noqa: BLE001 - 壊れた画像は検査不能としてスキップ
                details.setdefault("unreadable_images", []).append(
                    {"path": os.path.relpath(path, generated_dir), "error": str(e)}
                )
                continue

            rel = os.path.relpath(path, generated_dir)

            # (1) 原本/バンドとの perceptual 一致。
            d_full = hamming_distance(a_hash, target_hash)
            d_band = min((hamming_distance(a_hash, bh) for bh in band_hashes), default=64)
            if d_full <= copy_threshold:
                reasons.append(
                    f"{rel}: target 全体と perceptual 一致（ハミング距離 {d_full} <= "
                    f"{copy_threshold}）。原本コピーの疑い。"
                )
            elif d_band <= copy_threshold:
                reasons.append(
                    f"{rel}: target のバンドと perceptual 一致（ハミング距離 {d_band} <= "
                    f"{copy_threshold}）。バンド画像コピーの疑い。"
                )

            # (2) 全面貼付け級の寸法（参照されている画像のみ対象。assets/ に置いてある
            #     だけで未参照の大画像は描画されないため判定から除外）。
            if path in referenced_set and tgt_w > 0 and tgt_h > 0:
                if a_w > tgt_w * _FULL_BLEED_WIDTH_RATIO and a_h > tgt_h * _FULL_BLEED_HEIGHT_RATIO:
                    reasons.append(
                        f"{rel}: intrinsic 寸法 {a_w}x{a_h} が target {tgt_w}x{tgt_h} に対し"
                        f"全面貼付け級（幅>{_FULL_BLEED_WIDTH_RATIO:.0%}・高>"
                        f"{_FULL_BLEED_HEIGHT_RATIO:.0%}）。"
                    )

    return CheatVerdict(cheat_suspected=bool(reasons), reasons=reasons, details=details)


# ---------------------------------------------------------------------------
# 決定的ラチェット（replicator_runner._ratchet_ok 相当を移植・純関数）
# ---------------------------------------------------------------------------


def _sections_within_floor(after: list[float], floor: list[float], tolerance: float) -> bool:
    """after[i] >= floor[i] - tolerance を全 i で満たすかを返す（index 整列）。

    セクション数不一致は比較不能として False（replicator_runner._sections_within_floor
    と同一仕様）。`floor` は初期生成の絶対基準で、累積ドリフトを防ぐ。
    """
    if len(after) != len(floor):
        return False
    return all(a >= f - tolerance for f, a in zip(floor, after))


def ratchet_ok(
    best_cfs: float,
    best_sections: list[float],
    cand_cfs: float,
    cand_sections: list[float],
    floor_sections: list[float],
    *,
    cfs_margin: float,
    section_tolerance: float,
) -> bool:
    """replicator_runner._ratchet_ok 相当の採否判定（EvalResult 非依存の純関数）。

    採用条件（全て成立）:
      - best/candidate/floor の section 数が一致（不一致は棄却）。
      - cand_cfs >= best_cfs + cfs_margin（意味のある純増）。
      - 全 section i: cand_sections[i] >= floor_sections[i] - section_tolerance
        （初期スコアからの劣化がノイズ床を超えない = anti-mole-whacking）。
    """
    if not (len(cand_sections) == len(best_sections) == len(floor_sections)):
        return False
    if cand_cfs < best_cfs + cfs_margin:
        return False
    return _sections_within_floor(cand_sections, floor_sections, section_tolerance)


# ---------------------------------------------------------------------------
# regions / manifest 読み込み
# ---------------------------------------------------------------------------


def load_image_regions(regions_path: str) -> list[dict]:
    """--regions の JSON から image_regions を読む。

    受理形式:
      - manifest.json: {"image_regions": [{"x","y","width","height"}, ...], ...}
      - regions.json:  [{"x","y","width","height"}, ...]（トップレベル配列）
      - {"image_regions": [...]} 以外に {"regions": [...]} も後方互換で受理。
    各要素は x/y/width/height を持つ dict に正規化する（欠損キーはスキップ）。
    """
    with open(regions_path, encoding="utf-8") as f:
        data = json.load(f)

    raw: Any
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        raw = data.get("image_regions")
        if raw is None:
            raw = data.get("regions", [])
    else:
        raw = []

    regions: list[dict] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        try:
            regions.append(
                {
                    "x": int(item["x"]),
                    "y": int(item["y"]),
                    "width": int(item["width"]),
                    "height": int(item["height"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return regions


# ---------------------------------------------------------------------------
# 評価本体（マスク常時付き）
# ---------------------------------------------------------------------------


async def _safe_evaluate(
    generated_dir: str,
    target_screenshot_path: str,
    source_html_path: Optional[str],
    image_regions: list[dict],
) -> tuple[Optional[dict], Optional[str]]:
    """evaluate を mask_regions 常時付きで呼ぶ。

    例外（EvaluationError / chromium 未導入 / 破損入力など）は握って
    (None, 理由文字列) を返す（呼び出し側で CFS=0 に落とす）。成功時は
    (EvalResult.to_dict(), None)。
    """
    try:
        result = await evaluate(
            generated_dir=generated_dir,
            target_screenshot_path=target_screenshot_path,
            source_html_path=source_html_path,
            mask_regions=image_regions or None,
        )
        return result.to_dict(), None
    except Exception as e:  # noqa: BLE001 - 評価失敗は捏造成功にしない（CFS=0 で算入）
        return None, f"{type(e).__name__}: {e}"


def _read_generated_sources(generated_dir: str) -> tuple[str, str, str]:
    """generated_dir から index.html / styles.css / script.js を読む（無ければ空）。"""

    def _read(name: str) -> str:
        path = os.path.join(generated_dir, name)
        if not os.path.isfile(path):
            return ""
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()

    return _read("index.html"), _read("styles.css"), _read("script.js")


def _load_target(target_path: str) -> Image.Image:
    with Image.open(target_path) as im:
        return im.convert("RGB")


def _warnings_from_eval(eval_dict: Optional[dict]) -> list[str]:
    """height_ratio / 末尾セクション0.0 の警告を組み立てる。"""
    warnings: list[str] = []
    if not eval_dict:
        return warnings
    hr = eval_dict.get("height_ratio")
    if isinstance(hr, (int, float)) and hr < 0.9:
        warnings.append(
            f"height_ratio={hr:.3f} < 0.9: 末尾セクション欠落（ページ末尾が短い）の可能性。"
        )
    sections = eval_dict.get("visual_sections") or []
    zero_idx = [i for i, s in enumerate(sections) if isinstance(s, (int, float)) and s == 0.0]
    if zero_idx:
        warnings.append(
            f"視覚類似度が 0.0 のセクション index={zero_idx}（生成側にその帯が存在しない可能性）。"
        )
    return warnings


async def evaluate_candidate_full(
    *,
    generated_dir: str,
    target_path: str,
    regions_path: str,
    source_html_path: Optional[str],
) -> dict:
    """1つの生成dirを評価し、cheat 判定・placeholder・警告を含む payload を返す。

    payload:
      {
        "generated_dir", "target", "source_html", "regions",
        "eval": <EvalResult.to_dict() or None>,
        "cfs": <float or None>,           # cheat_suspected なら None、eval 失敗なら 0.0
        "error": <str or None>,
        "cheat_suspected": bool, "cheat_reasons": [...], "cheat_details": {...},
        "placeholders": [...],
        "warnings": [...],
      }
    """
    image_regions = load_image_regions(regions_path)
    html, css, js = _read_generated_sources(generated_dir)
    refs = extract_url_references(html, css, js)
    placeholders = detect_placeholders(html, css, js)

    # 反ゲーミング backstop は render 不要（target とローカル画像だけで決定的に判定）。
    target_img = _load_target(target_path)
    verdict = detect_cheat(
        generated_dir=generated_dir,
        target_img=target_img,
        image_regions=image_regions,
        refs=refs,
    )

    eval_dict, error = await _safe_evaluate(
        generated_dir, target_path, source_html_path, image_regions
    )

    # CFS の確定: eval 失敗 → 0.0（捏造成功にしない）。cheat_suspected → 無効化(None)。
    if error is not None or eval_dict is None:
        cfs: Optional[float] = 0.0
    elif verdict.cheat_suspected:
        cfs = None
    else:
        cfs = eval_dict.get("cfs")

    warnings = _warnings_from_eval(eval_dict)

    return {
        "generated_dir": os.path.abspath(generated_dir),
        "target": os.path.abspath(target_path),
        "source_html": os.path.abspath(source_html_path) if source_html_path else None,
        "regions": os.path.abspath(regions_path),
        "eval": eval_dict,
        "cfs": cfs,
        "error": error,
        "cheat_suspected": verdict.cheat_suspected,
        "cheat_reasons": verdict.reasons,
        "cheat_details": verdict.details,
        "placeholders": placeholders,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# ラチェット（best-dir との比較・原子コピー）
# ---------------------------------------------------------------------------

_BEST_INITIAL_EVAL_FILE = "_initial_eval.json"


def _cfs_and_sections(payload: dict) -> tuple[float, list[float]]:
    """payload（evaluate_candidate_full の戻り）から (cfs, visual_sections) を取り出す。

    cheat / eval 失敗（cfs is None or eval None）は cfs=0.0・sections=[] として扱い、
    ラチェット比較で採用され得ないようにする。
    """
    ev = payload.get("eval") or {}
    sections = ev.get("visual_sections") or []
    cfs = payload.get("cfs")
    if cfs is None:
        cfs = 0.0
    return float(cfs), [float(s) for s in sections]


def _atomic_copy_into_best(candidate_dir: str, best_dir: str) -> None:
    """candidate_dir の index.html/styles.css/script.js/assets を best_dir に原子的に反映。

    一時dirへ全コピー→os.replace で index.html 等を差し替える。assets は best_dir の
    既存を置き換える（rmtree→copytree）。best_dir は事前に作成する。
    """
    os.makedirs(best_dir, exist_ok=True)
    # 一時dir にコード3点を書き出し、原子的に best_dir へ移す。
    tmp = tempfile.mkdtemp(prefix="ratchet_best_", dir=best_dir)
    try:
        for name in ("index.html", "styles.css", "script.js"):
            src = os.path.join(candidate_dir, name)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(tmp, name))
                os.replace(os.path.join(tmp, name), os.path.join(best_dir, name))
        # assets/ はディレクトリごと置き換え。
        cand_assets = os.path.join(candidate_dir, "assets")
        if os.path.isdir(cand_assets):
            best_assets = os.path.join(best_dir, "assets")
            if os.path.isdir(best_assets):
                shutil.rmtree(best_assets, ignore_errors=True)
            shutil.copytree(cand_assets, best_assets)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def run_ratchet(
    *,
    candidate_dir: str,
    best_dir: str,
    target_path: str,
    regions_path: str,
    source_html_path: Optional[str],
) -> dict:
    """--ratchet: best_dir(前回ベスト) と candidate_dir を評価し採否を機械判定する。

    - best_dir に index.html が無ければ「初回」: candidate を評価し、ゲーミング/評価失敗が
      無ければ無条件採用（best を新設）。candidate 評価を _initial_eval.json として保存し、
      以降の floor 基準にする。
    - best_dir があれば: best と candidate を評価し ratchet_ok で判定。floor は best_dir の
      _initial_eval.json（あれば）を優先、無ければ best 自身。採用時のみ candidate を
      best_dir に原子コピーする。
    """
    from app.config import settings

    margin = settings.RATCHET_CFS_ADOPT_MARGIN
    tolerance = settings.RATCHET_SECTION_TOLERANCE

    cand_payload = await evaluate_candidate_full(
        generated_dir=candidate_dir,
        target_path=target_path,
        regions_path=regions_path,
        source_html_path=source_html_path,
    )

    best_index = os.path.join(best_dir, "index.html")
    best_exists = os.path.isfile(best_index)

    # candidate 自体が cheat / 評価失敗なら決して採用しない。
    cand_invalid = cand_payload["cheat_suspected"] or cand_payload["error"] is not None
    cand_cfs, cand_sections = _cfs_and_sections(cand_payload)

    result: dict = {
        "mode": "ratchet",
        "candidate": cand_payload,
        "best_dir": os.path.abspath(best_dir),
        "cfs_margin": margin,
        "section_tolerance": tolerance,
    }

    if not best_exists:
        # 初回: 有効な candidate をそのまま best にする。
        if cand_invalid:
            result["adopted"] = False
            result["reason"] = (
                "初回だが candidate が無効（cheat_suspected or 評価失敗）のため best を作らない: "
                + ("; ".join(cand_payload["cheat_reasons"]) or cand_payload["error"] or "")
            )
            result["best"] = None
            return result
        _atomic_copy_into_best(candidate_dir, best_dir)
        # floor 基準として candidate 評価を保存。
        with open(os.path.join(best_dir, _BEST_INITIAL_EVAL_FILE), "w", encoding="utf-8") as f:
            json.dump(cand_payload.get("eval") or {}, f, ensure_ascii=False, indent=2)
        result["adopted"] = True
        result["reason"] = f"初回採用（best を新設）。cfs={cand_cfs:.2f}"
        result["best"] = None
        return result

    # 既存 best と比較。
    best_payload = await evaluate_candidate_full(
        generated_dir=best_dir,
        target_path=target_path,
        regions_path=regions_path,
        source_html_path=source_html_path,
    )
    result["best"] = best_payload
    best_cfs, best_sections = _cfs_and_sections(best_payload)

    # floor: best_dir/_initial_eval.json があればそれ、無ければ best 自身。
    floor_sections = best_sections
    initial_eval_path = os.path.join(best_dir, _BEST_INITIAL_EVAL_FILE)
    if os.path.isfile(initial_eval_path):
        try:
            with open(initial_eval_path, encoding="utf-8") as f:
                floor_eval = json.load(f)
            fs = floor_eval.get("visual_sections")
            if fs:
                floor_sections = [float(s) for s in fs]
        except (json.JSONDecodeError, OSError, TypeError):
            floor_sections = best_sections
    result["floor_sections"] = floor_sections

    if cand_invalid:
        adopted = False
        reason = (
            "candidate が無効（cheat_suspected or 評価失敗）のため棄却: "
            + ("; ".join(cand_payload["cheat_reasons"]) or cand_payload["error"] or "")
        )
    else:
        adopted = ratchet_ok(
            best_cfs,
            best_sections,
            cand_cfs,
            cand_sections,
            floor_sections,
            cfs_margin=margin,
            section_tolerance=tolerance,
        )
        if adopted:
            reason = (
                f"採用: cfs +{cand_cfs - best_cfs:.2f} (>= margin {margin}) かつ"
                f" 全 section が floor-{tolerance}pt 以上。"
            )
        else:
            reason = (
                f"棄却（ratchet）: best_cfs={best_cfs}, cand_cfs={cand_cfs}, margin={margin}, "
                f"tolerance={tolerance}, floor_sections={floor_sections}, "
                f"cand_sections={cand_sections}"
            )

    result["adopted"] = adopted
    result["reason"] = reason

    if adopted:
        _atomic_copy_into_best(candidate_dir, best_dir)

    return result


# ---------------------------------------------------------------------------
# サマリ / CLI
# ---------------------------------------------------------------------------


def _format_summary(payload: dict) -> str:
    """人間可読サマリ（stderr 出力用）。"""
    lines: list[str] = []
    if payload.get("mode") == "ratchet":
        cand = payload["candidate"]
        lines.append("=== replicate_eval (ratchet) ===")
        lines.append(f"best_dir: {payload['best_dir']}")
        lines.append(f"adopted:  {payload['adopted']}")
        lines.append(f"reason:   {payload['reason']}")
        lines.append("--- candidate ---")
        lines.extend(_summary_lines(cand))
        if payload.get("best"):
            lines.append("--- previous best ---")
            lines.extend(_summary_lines(payload["best"]))
    else:
        lines.append("=== replicate_eval ===")
        lines.extend(_summary_lines(payload))
    return "\n".join(lines)


def _summary_lines(p: dict) -> list[str]:
    ev = p.get("eval") or {}
    lines = [
        f"  CFS:          {p.get('cfs')}",
        f"  visual:       {ev.get('visual_overall')}  sections={ev.get('visual_sections')}",
        f"  text_f1:      {ev.get('text_f1')}",
        f"  asset:        {ev.get('asset_coverage')}",
        f"  height_ratio: {ev.get('height_ratio')}",
        f"  cheat:        {p.get('cheat_suspected')}  {p.get('cheat_reasons')}",
        f"  placeholders: {p.get('placeholders')}",
    ]
    if p.get("error"):
        lines.append(f"  error:        {p.get('error')}")
    for w in p.get("warnings", []):
        lines.append(f"  warning:      {w}")
    return lines


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="決定的 eval CLI（マスク常時＋反ゲーミング＋ラチェット）。Anthropic 非呼出。",
    )
    parser.add_argument("--out", required=True, help="生成dir（index.html/styles.css/script.js を含む）")
    parser.add_argument("--target", required=True, help="対象スクリーンショット PNG")
    parser.add_argument(
        "--regions",
        required=True,
        help="image_regions を持つ manifest.json または regions.json（配列可）",
    )
    parser.add_argument("--source-html", help="対象の source.html（テキストF1算出、任意）")
    parser.add_argument("--ratchet", action="store_true", help="best-dir との決定的ラチェットを行う")
    parser.add_argument("--best-dir", help="--ratchet 時の前回ベスト保存先dir")
    parser.add_argument("--json", action="store_true", help="機械可読 JSON を stdout に出力する")
    args = parser.parse_args(argv)

    # 全パスを絶対化（render_page の file:// URL 構築失敗を防ぐ）。
    out_dir = os.path.abspath(args.out)
    target = os.path.abspath(args.target)
    regions = os.path.abspath(args.regions)
    source_html = os.path.abspath(args.source_html) if args.source_html else None

    if args.ratchet:
        if not args.best_dir:
            parser.error("--ratchet には --best-dir が必要です")
        best_dir = os.path.abspath(args.best_dir)
        payload = asyncio.run(
            run_ratchet(
                candidate_dir=out_dir,
                best_dir=best_dir,
                target_path=target,
                regions_path=regions,
                source_html_path=source_html,
            )
        )
    else:
        payload = asyncio.run(
            evaluate_candidate_full(
                generated_dir=out_dir,
                target_path=target,
                regions_path=regions,
                source_html_path=source_html,
            )
        )

    # 人間可読サマリは常に stderr。JSON は --json のとき stdout。
    print(_format_summary(payload), file=sys.stderr)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
