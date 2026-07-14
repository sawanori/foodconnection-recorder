#!/usr/bin/env python3
"""決定的 baseline CLI（agent-skill task_002）: API版出力の同マスク再評価。

目的: API版（Anthropic 従量課金・claude-opus-4-8）の既存出力（`output/final_case_*/`）を
`replicate_eval.py` と同じマスク方針（image_regions を常時マスクして layout/text/構造を
測る）で再評価し、スキル経路との「公平な比較基準」を作る。**新規生成は行わず、
Anthropic API も一切呼ばない**（API版の完成物を読むだけ）ため API 費用はゼロ。

image_regions の出所（このスクリプト固有の割り切り）:
  各ケースの生成dir（`output/final_case_<name>/assets/`）のアセットファイル名は
  `sec<Y>_img<N>.png` の形式で、タイル分割生成時にそのアセットを配置した y 座標
  （target 座標系）を符号化している（base_image_generator のセクション分割に由来）。
  metrics_json に image_regions は保存されていないため、この命名規則と各 PNG の
  intrinsic 寸法から `{x:0, y:Y, width:target幅, height:PNG高さ}` という
  **フル幅バンド近似**で矩形を復元する（「自ケースの API 出力は自分の画像を自分の
  y 位置に置いた」という前提に基づき、各ケースは自分自身の image_regions で
  自分をマスクする＝公平）。ファイル名がパターンに合わず y を復元できない場合は
  縦3分割の中央帯（ページ高の 1/3〜2/3）にフォールバックし、その旨を記録する。

【厳守】このCLIは Anthropic API を一切呼ばない。Anthropic クライアント生成や
メッセージ生成 API 呼び出しのコードを書かず、import 時にもクライアントは生成されない。

使い方（backend/ を CWD として実行）:
    venv/bin/python scripts/replicate_baseline_masked.py [--final-eval-results <path>]
        [--out-baseline <path>] [--out-regions <path>]

出力:
  docs/plan/agent-skill/api_baseline_masked.json
  docs/plan/agent-skill/case_regions.json
"""
import argparse
import asyncio
import json
import os
import re
import sys
from typing import Any, Optional

# backend/ を import ルートに、scripts/ を import パスに追加。
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_BACKEND_ROOT)
_SCRIPTS_DIR = os.path.join(_BACKEND_ROOT, "scripts")
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from PIL import Image  # noqa: E402  (既存依存)

# NOTE: evaluation は import しても Anthropic クライアントを構築しない
# （replicate_eval.py と同じ理由）。baseline は既知の正当な完成物（API版出力）を
# 再評価するだけなので、replicate_eval.evaluate_candidate_full の cheat backstop
# （原本貼付けの疑いで CFS を無効化する仕組み）は通さず、evaluation.evaluate を
# mask_regions 付きで直接呼ぶ（フル幅バンド近似は本質的にページ面積の大半を覆う
# ため、cheat backstop の masked_area 上限に必ず抵触してしまい、baseline 用途には
# 適用できない）。
from app.services.replicator.evaluation import evaluate  # noqa: E402

_DEFAULT_FINAL_EVAL_RESULTS = os.path.join(_REPO_ROOT, "docs", "eval", "final_eval_results.json")
_DEFAULT_OUT_BASELINE = os.path.join(
    _REPO_ROOT, "docs", "plan", "agent-skill", "api_baseline_masked.json"
)
_DEFAULT_OUT_REGIONS = os.path.join(
    _REPO_ROOT, "docs", "plan", "agent-skill", "case_regions.json"
)

# `sec<Y>_img<N>.png` 形式のアセットファイル名から y 座標を復元する正規表現。
_ASSET_NAME_RE = re.compile(r"^sec(\d+)_img(\d+)\.png$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# ケース解決（final_eval_results.json → 生成dir/target/source_html）
# ---------------------------------------------------------------------------


def resolve_cases(final_eval_results_path: str) -> list[dict[str, Any]]:
    """final_eval_results.json から各ケースの (name, generated_dir, target, source_html) を解決する。

    `final_generated_dir` を生成dirとして採用する（API確定結果 = final_eval が指す成果物）。
    `final_eval.details` から target_screenshot_path / source_html_path を取り出す。
    """
    with open(final_eval_results_path, encoding="utf-8") as f:
        data = json.load(f)

    cases: list[dict[str, Any]] = []
    for r in data.get("results", []):
        name = r.get("name")
        generated_dir = r.get("final_generated_dir")
        final_eval = r.get("final_eval") or {}
        details = final_eval.get("details") or {}
        target = details.get("target_screenshot_path")
        source_html = details.get("source_html_path")
        unmasked_cfs = final_eval.get("cfs")
        cases.append(
            {
                "name": name,
                "generated_dir": generated_dir,
                "target": target,
                "source_html": source_html,
                "unmasked_cfs": unmasked_cfs,
            }
        )
    return cases


# ---------------------------------------------------------------------------
# アセット名 → y 座標パース（純関数）
# ---------------------------------------------------------------------------


def parse_asset_y(filename: str) -> Optional[int]:
    """`sec<Y>_img<N>.png` 形式のファイル名から y 座標（int）を返す。パース不能は None。"""
    m = _ASSET_NAME_RE.match(filename)
    if not m:
        return None
    return int(m.group(1))


# ---------------------------------------------------------------------------
# image_regions 復元（フル幅バンド近似 + フォールバック）
# ---------------------------------------------------------------------------


def build_case_regions(
    generated_dir: str, target_width: int, target_height: int
) -> dict[str, Any]:
    """generated_dir/assets/ の各 PNG から image_regions を復元する。

    各 `sec<Y>_img<N>.png` について {x:0, y:Y, width:target_width, height:PNG実高さ} を
    フル幅バンド近似で構築する。パースできたアセットが1つも無ければ、縦3分割の中央帯
    ({x:0, y:target_height/3, width:target_width, height:target_height/3}) に
    フォールバックし、region_source="fallback_center_band" を返す。
    """
    assets_dir = os.path.join(generated_dir, "assets")
    regions: list[dict[str, int]] = []
    unparsed: list[str] = []

    if os.path.isdir(assets_dir):
        for name in sorted(os.listdir(assets_dir)):
            if not name.lower().endswith(".png"):
                continue
            y = parse_asset_y(name)
            if y is None:
                unparsed.append(name)
                continue
            path = os.path.join(assets_dir, name)
            try:
                with Image.open(path) as im:
                    h = im.height
            except Exception:  # noqa: BLE001 - 壊れた画像はこのアセットだけスキップ
                unparsed.append(name)
                continue
            regions.append({"x": 0, "y": y, "width": target_width, "height": h})

    if regions:
        return {
            "region_source": "asset_filename_band" if not unparsed else "asset_filename_band_partial",
            "image_regions": regions,
            "unparsed_assets": unparsed,
        }

    # フォールバック: 縦3分割の中央帯。
    band_h = max(1, target_height // 3)
    fallback_region = {"x": 0, "y": band_h, "width": target_width, "height": band_h}
    return {
        "region_source": "fallback_center_band",
        "image_regions": [fallback_region],
        "unparsed_assets": unparsed,
    }


# ---------------------------------------------------------------------------
# メイン処理
# ---------------------------------------------------------------------------


async def build_baseline(
    final_eval_results_path: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """全ケースを同マスク再評価し (api_baseline_masked, case_regions) を返す。"""
    cases = resolve_cases(final_eval_results_path)

    baseline_cases: list[dict[str, Any]] = []
    case_regions: dict[str, Any] = {}

    for case in cases:
        name = case["name"]
        generated_dir = case["generated_dir"]
        target = case["target"]
        source_html = case["source_html"]
        gt = bool(source_html and os.path.exists(source_html))

        if not generated_dir or not os.path.isdir(generated_dir) or not target or not os.path.exists(target):
            baseline_cases.append(
                {
                    "name": name,
                    "gt": gt,
                    "region_source": None,
                    "masked_cfs": 0.0,
                    "masked_visual": None,
                    "text_f1": None,
                    "height_ratio": None,
                    "unmasked_cfs": case.get("unmasked_cfs"),
                    "error": "generated_dir または target が存在しません",
                }
            )
            continue

        with Image.open(target) as tgt_im:
            tgt_w, tgt_h = tgt_im.width, tgt_im.height

        region_info = build_case_regions(generated_dir, tgt_w, tgt_h)
        case_regions[name] = {
            "generated_dir": generated_dir,
            "target": target,
            "target_width": tgt_w,
            "target_height": tgt_h,
            **region_info,
        }

        # evaluation.evaluate を mask_regions 常時付きで直接呼ぶ（app/ 無改変・既存
        # 関数を import して使うだけ）。エラーは握って cfs=0.0（捏造成功にしない）。
        try:
            result = await evaluate(
                generated_dir=generated_dir,
                target_screenshot_path=target,
                source_html_path=source_html if gt else None,
                mask_regions=region_info["image_regions"] or None,
            )
            ev = result.to_dict()
            baseline_cases.append(
                {
                    "name": name,
                    "gt": gt,
                    "region_source": region_info["region_source"],
                    "masked_cfs": ev.get("cfs"),
                    "masked_visual": ev.get("visual_overall"),
                    "text_f1": ev.get("text_f1"),
                    "height_ratio": ev.get("height_ratio"),
                    "unmasked_cfs": case.get("unmasked_cfs"),
                    "error": None,
                }
            )
        except Exception as e:  # noqa: BLE001 - 評価失敗は CFS=0 で算入（捏造成功にしない）
            baseline_cases.append(
                {
                    "name": name,
                    "gt": gt,
                    "region_source": region_info["region_source"],
                    "masked_cfs": 0.0,
                    "masked_visual": None,
                    "text_f1": None,
                    "height_ratio": None,
                    "unmasked_cfs": case.get("unmasked_cfs"),
                    "error": f"{type(e).__name__}: {e}",
                }
            )

    api_baseline_masked = {"cases": baseline_cases}
    return api_baseline_masked, {"cases": case_regions}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="API版出力（final_case_*）を同マスク方針で再評価し公平比較基準を作る。Anthropic 非呼出。",
    )
    parser.add_argument("--final-eval-results", default=_DEFAULT_FINAL_EVAL_RESULTS)
    parser.add_argument("--out-baseline", default=_DEFAULT_OUT_BASELINE)
    parser.add_argument("--out-regions", default=_DEFAULT_OUT_REGIONS)
    args = parser.parse_args(argv)

    api_baseline_masked, case_regions = asyncio.run(build_baseline(args.final_eval_results))

    os.makedirs(os.path.dirname(args.out_baseline), exist_ok=True)
    with open(args.out_baseline, "w", encoding="utf-8") as f:
        json.dump(api_baseline_masked, f, ensure_ascii=False, indent=2)
    with open(args.out_regions, "w", encoding="utf-8") as f:
        json.dump(case_regions, f, ensure_ascii=False, indent=2)

    masked_vals = [
        c["masked_cfs"]
        for c in api_baseline_masked["cases"]
        if isinstance(c.get("masked_cfs"), (int, float))
    ]
    unmasked_vals = [
        c["unmasked_cfs"]
        for c in api_baseline_masked["cases"]
        if isinstance(c.get("unmasked_cfs"), (int, float))
    ]
    print("=== replicate_baseline_masked ===", file=sys.stderr)
    print(f"cases: {len(api_baseline_masked['cases'])}", file=sys.stderr)
    if masked_vals:
        print(f"masked_cfs mean:   {sum(masked_vals)/len(masked_vals):.2f}", file=sys.stderr)
    if unmasked_vals:
        print(f"unmasked_cfs mean: {sum(unmasked_vals)/len(unmasked_vals):.2f}", file=sys.stderr)
    for c in api_baseline_masked["cases"]:
        print(
            f"  {c['name']}: gt={c['gt']} region_source={c['region_source']} "
            f"masked_cfs={c['masked_cfs']} unmasked_cfs={c['unmasked_cfs']}",
            file=sys.stderr,
        )
    print(f"wrote: {args.out_baseline}", file=sys.stderr)
    print(f"wrote: {args.out_regions}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
