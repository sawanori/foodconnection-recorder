#!/usr/bin/env python3
"""
評価ハーネス CLI

生成物 (dir) と対象スクリーンショット (PNG) を評価し CFS を算出する。

使い方（backend/ を CWD として実行）:

  単一評価:
    python scripts/run_eval.py --generated-dir DIR --target-screenshot PNG [--source-html HTML]

  ゴールデンセット一括評価:
    python scripts/run_eval.py --golden

結果は JSON で stdout に出力し、同時に docs/eval/results/{timestamp}.json に保存する。
ゴールデンマニフェスト (docs/eval/golden/manifest.json) が無い場合は
「task_002 で作成予定」と明示して exit 1 する。
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime

# backend/ を import ルートに追加（scripts/ から app.* を解決するため）。
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

# リポジトリルート（backend/ の親）。docs/ の位置解決に使う。
_REPO_ROOT = os.path.dirname(_BACKEND_ROOT)

from app.services.replicator.evaluation import EvalResult, evaluate  # noqa: E402

# ゴールデン関連パス。
GOLDEN_MANIFEST_PATH = os.path.join(_REPO_ROOT, "docs", "eval", "golden", "manifest.json")
RESULTS_DIR = os.path.join(_REPO_ROOT, "docs", "eval", "results")


async def _evaluate_single(
    generated_dir: str,
    target_screenshot: str,
    source_html: str | None,
) -> dict:
    # 相対パスのまま渡すと render_page() 内の file:// URL 構築で失敗しうるため、
    # CLI 引数の時点で防御的に絶対パス化しておく。
    generated_dir = os.path.abspath(generated_dir)
    target_screenshot = os.path.abspath(target_screenshot)
    if source_html:
        source_html = os.path.abspath(source_html)
    result: EvalResult = await evaluate(
        generated_dir=generated_dir,
        target_screenshot_path=target_screenshot,
        source_html_path=source_html,
    )
    return result.to_dict()


def _add_note(payload: dict, note: str | None) -> dict:
    """task_013: 比較実験ラベル用の任意 `notes` フィールドを payload に追加する。

    note が None（--note 未指定）の場合は payload をそのまま返し、既存の
    出力形式（notes キー無し）との互換性を維持する。
    """
    if note is None:
        return payload
    return {**payload, "notes": note}


async def _evaluate_golden() -> dict:
    """ゴールデンマニフェストの全ケースを評価する。

    manifest.json の想定形（task_002 で確定）:
      {
        "cases": [
          {
            "name": "...",
            "generated_dir": "relative/or/abs/path",
            "target_screenshot": "relative/or/abs/path",
            "source_html": "relative/or/abs/path"   # 任意
          },
          ...
        ]
      }
    パスはマニフェストからの相対 or 絶対のどちらでも解決する。
    """
    if not os.path.exists(GOLDEN_MANIFEST_PATH):
        print(
            f"[run_eval] ゴールデンマニフェストが見つかりません: {GOLDEN_MANIFEST_PATH}\n"
            "[run_eval] これは task_002「ゴールデンセット整備」で作成予定です。",
            file=sys.stderr,
        )
        sys.exit(1)

    with open(GOLDEN_MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)

    manifest_dir = os.path.dirname(GOLDEN_MANIFEST_PATH)

    def _resolve(p: str | None) -> str | None:
        if not p:
            return None
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(manifest_dir, p))

    cases = manifest.get("cases", [])
    results: list[dict] = []
    for case in cases:
        name = case.get("name", "<unnamed>")
        generated_dir = _resolve(case.get("generated_dir"))
        target_screenshot = _resolve(case.get("target_screenshot"))
        source_html = _resolve(case.get("source_html"))

        if not generated_dir or not target_screenshot:
            results.append({"name": name, "error": "generated_dir / target_screenshot が未指定"})
            continue

        try:
            result = await evaluate(
                generated_dir=generated_dir,
                target_screenshot_path=target_screenshot,
                source_html_path=source_html,
            )
            results.append({"name": name, **result.to_dict()})
        except Exception as e:  # noqa: BLE001 - 1ケース失敗で全体を止めない
            results.append({"name": name, "error": str(e)})

    # 集計（エラーを除く CFS 平均）。
    valid = [r for r in results if "cfs" in r]
    summary = {
        "case_count": len(results),
        "evaluated": len(valid),
        "mean_cfs": round(sum(r["cfs"] for r in valid) / len(valid), 2) if valid else None,
    }
    return {"summary": summary, "cases": results}


def _save_results(payload: dict) -> str:
    os.makedirs(RESULTS_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(RESULTS_DIR, f"{timestamp}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Replicator 生成物の評価ハーネス（CFS 算出）",
    )
    parser.add_argument("--generated-dir", help="生成物ディレクトリ（index.html を含む）")
    parser.add_argument("--target-screenshot", help="対象スクリーンショット PNG のパス")
    parser.add_argument("--source-html", help="対象の source.html（テキストF1算出、任意）")
    parser.add_argument("--golden", action="store_true", help="ゴールデンセット一括評価")
    parser.add_argument(
        "--note",
        help="比較実験ラベル用の任意メモ（出力JSONの notes フィールドに記録。省略時は notes キーを出力しない）",
    )
    args = parser.parse_args()

    if args.golden:
        payload = asyncio.run(_evaluate_golden())
    else:
        if not args.generated_dir or not args.target_screenshot:
            parser.error("単一評価には --generated-dir と --target-screenshot が必要です（または --golden）")
        payload = asyncio.run(
            _evaluate_single(args.generated_dir, args.target_screenshot, args.source_html)
        )

    payload = _add_note(payload, args.note)

    out_path = _save_results(payload)
    payload_with_meta = {"result": payload, "saved_to": out_path}
    print(json.dumps(payload_with_meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
