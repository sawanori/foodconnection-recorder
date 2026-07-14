#!/usr/bin/env python3
"""
最終評価 CLI（task_014）

docs/eval/golden/manifest.json の各ケースについて:
  1. 新パイプライン（現行 backend/app/ の ReplicatorRunner._execute()、実 API）で
     output/final_<name>/ へ生成する（generate_baseline.py の _run_one_case を
     generated_dir だけ差し替えて再利用。リトライ1回は _run_one_case 内蔵のまま）
  2. 生成成功後、現行評価器 evaluate() で output/final_<name>/ を評価（final）
  3. 同じ現行評価器で既存の output/baseline_<name>/（あれば）を再評価
     （評価器バージョン差を排除した apples-to-apples 基準・baseline_recomputed）
  4. ジョブの metrics_json から検証ループ採否・usage・estimated_cost_usd を取得

全ケースを1プロセス内で直列実行し、結果を docs/eval/final_eval_results.json に
保存する。生成失敗ケースは success=false で記録して継続する（最低3ケース成功で
続行、全ケース失敗のみ中断）。

backend/ を CWD として実行することを想定:

  cd backend && venv/bin/python scripts/final_eval.py                # 全ケース
  cd backend && venv/bin/python scripts/final_eval.py --start 0 --count 4  # 分割実行

このスクリプトは backend/app/ 配下のコードを一切変更しない（読み取り専用で利用
するのみ）。output/baseline_*/ への書き込みも行わない（再評価のための読み取りの
み。生成先は必ず output/final_<name>/）。
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone

_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)
# scripts/ 自体も import ルートに追加し、generate_baseline を module として読み込む。
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_REPO_ROOT = os.path.dirname(_BACKEND_ROOT)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("final_eval")

GOLDEN_MANIFEST_PATH = os.path.join(_REPO_ROOT, "docs", "eval", "golden", "manifest.json")
RESULTS_OUTPUT_PATH = os.path.join(_REPO_ROOT, "docs", "eval", "final_eval_results.json")

MIN_SUCCESS_TO_CONTINUE = 3  # 最低3ケース成功で続行（全ケース失敗のみ中断）


def _resolve(manifest_dir: str, p: str | None) -> str | None:
    if not p:
        return None
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(manifest_dir, p))


async def _reevaluate_dir(
    generated_dir: str,
    target_screenshot: str,
    source_html: str | None,
    label: str,
) -> dict | None:
    """既存の生成物ディレクトリを現行評価器で（再）評価する。

    ディレクトリが存在しない、または index.html が無い場合は None を返す
    （baseline_<name>/ が無いケース＝比較不能として final-report 側で明示する）。
    """
    from app.services.replicator.evaluation import evaluate

    index_path = os.path.join(generated_dir, "index.html")
    if not os.path.isdir(generated_dir) or not os.path.exists(index_path):
        logger.warning("[%s] skip: %s に index.html がありません", label, generated_dir)
        return None

    try:
        result = await evaluate(
            generated_dir=generated_dir,
            target_screenshot_path=target_screenshot,
            source_html_path=source_html,
        )
        return result.to_dict()
    except Exception as e:  # noqa: BLE001 - 1件の再評価失敗で全体を止めない
        logger.warning("[%s] 再評価に失敗しました: %s", label, e)
        return {"error": str(e)}


async def _run_case(case: dict, manifest_dir: str) -> dict:
    """1ケースの生成＋評価（final / baseline_recomputed）を行い結果レコードを返す。"""
    # generate_baseline.py の _run_one_case をそのまま再利用する（読み取り専用の
    # 呼び出しであり backend/app/ は一切変更しない）。generated_dir だけ
    # output/final_<name>/ に差し替えたケース dict を渡す。
    from generate_baseline import _run_one_case  # type: ignore[import-not-found]
    from sqlalchemy import select

    from app.database import get_session
    from app.models import ReplicationJobModel

    name = case["name"]
    target_screenshot = _resolve(manifest_dir, case["target_screenshot"])
    source_html = _resolve(manifest_dir, case.get("source_html"))
    baseline_generated_dir = _resolve(manifest_dir, case["generated_dir"])  # output/baseline_<name>

    final_case = dict(case)
    final_case["generated_dir"] = os.path.join("..", "..", "..", "output", f"final_{name}")

    logger.info("=== [%s] 新パイプライン生成開始 ===", name)
    gen_start = time.time()
    gen_record = await _run_one_case(final_case, manifest_dir)
    gen_elapsed = time.time() - gen_start
    logger.info(
        "[%s] 生成完了: success=%s status=%s elapsed=%.1fs",
        name, gen_record.get("success"), gen_record.get("status"), gen_elapsed,
    )

    result: dict = {
        "name": name,
        "generation": gen_record,
        "final_generated_dir": _resolve(manifest_dir, final_case["generated_dir"]),
        "baseline_generated_dir": baseline_generated_dir,
    }

    # --- metrics_json（検証ループ採否・usage・cost）を job から取得。---
    job_id = gen_record.get("job_id")
    metrics: dict | None = None
    if job_id:
        try:
            async with get_session() as session:
                r = await session.execute(
                    select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
                )
                job = r.scalar_one_or_none()
                if job is not None and job.metrics_json:
                    metrics = json.loads(str(job.metrics_json))
        except Exception as e:  # noqa: BLE001
            logger.warning("[%s] metrics_json の取得に失敗しました: %s", name, e)
    result["metrics_json"] = metrics

    # --- final 評価（新パイプライン出力、現行評価器）。---
    if gen_record.get("success"):
        result["final_eval"] = await _reevaluate_dir(
            result["final_generated_dir"], target_screenshot, source_html, label=f"{name}/final"
        )
    else:
        result["final_eval"] = None

    # --- baseline_recomputed（既存 baseline 出力を現行評価器で再評価）。---
    result["baseline_recomputed_eval"] = await _reevaluate_dir(
        baseline_generated_dir, target_screenshot, source_html, label=f"{name}/baseline_recomputed"
    )

    result["success"] = bool(gen_record.get("success")) and result["final_eval"] is not None
    return result


async def main_async(start: int, count: int | None) -> dict:
    if not os.path.exists(GOLDEN_MANIFEST_PATH):
        print(f"[final_eval] manifest not found: {GOLDEN_MANIFEST_PATH}", file=sys.stderr)
        sys.exit(1)

    with open(GOLDEN_MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)

    manifest_dir = os.path.dirname(GOLDEN_MANIFEST_PATH)
    cases = manifest.get("cases", [])
    end = len(cases) if count is None else min(len(cases), start + count)
    selected = cases[start:end]

    results: list[dict] = []
    for case in selected:
        record = await _run_case(case, manifest_dir)
        results.append(record)
        # 途中経過を都度書き出す（長時間実行のため、中断時も部分結果が残る）。
        _save_merged(results)

    success_count = sum(1 for r in results if r.get("success"))
    if selected and success_count == 0:
        logger.error("全ケースが生成に失敗しました。中断します。")

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "case_count": len(results),
        "success_count": success_count,
        "results": results,
    }
    return payload


def _merge_into_existing(new_results: list[dict]) -> dict:
    """既存の final_eval_results.json へケース単位でマージした payload を返す。

    --start/--count による分割実行を許容するため（1呼び出しがフォアグラウンドで
    完走する前提で、全体を複数回に分けて呼べるようにする）。
    """
    existing_results: list[dict] = []
    if os.path.exists(RESULTS_OUTPUT_PATH):
        try:
            with open(RESULTS_OUTPUT_PATH, encoding="utf-8") as f:
                existing_results = json.load(f).get("results", [])
        except (json.JSONDecodeError, OSError):
            existing_results = []

    by_name = {r.get("name"): r for r in existing_results}
    for r in new_results:
        by_name[r.get("name")] = r
    # マニフェスト順を保つため、名前一致で並べ替える試みは行わず、
    # 既存＋新規の挿入順（新規が優先で上書き）のまま出力する。
    merged = list(by_name.values())
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "case_count": len(merged),
        "success_count": sum(1 for r in merged if r.get("success")),
        "results": merged,
    }


def _save_merged(new_results: list[dict]) -> None:
    merged_payload = _merge_into_existing(new_results)
    os.makedirs(os.path.dirname(RESULTS_OUTPUT_PATH), exist_ok=True)
    with open(RESULTS_OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(merged_payload, f, ensure_ascii=False, indent=2)


def _print_summary(payload: dict) -> None:
    """final CFS 平均・範囲、baseline_recomputed 平均、オリジナル baseline との
    対照を stdout に出力する。"""
    results = payload.get("results", [])

    final_cfs_values = [
        r["final_eval"]["cfs"]
        for r in results
        if r.get("final_eval") and "cfs" in r["final_eval"]
    ]
    baseline_recomputed_values = [
        r["baseline_recomputed_eval"]["cfs"]
        for r in results
        if r.get("baseline_recomputed_eval") and "cfs" in r["baseline_recomputed_eval"]
    ]

    print("\n" + "=" * 70)
    print("[final_eval] 集計サマリ")
    print("=" * 70)
    print(f"ケース数: {payload.get('case_count')}  成功: {payload.get('success_count')}")

    if final_cfs_values:
        print(
            f"final CFS: 平均 {sum(final_cfs_values) / len(final_cfs_values):.2f}  "
            f"範囲 {min(final_cfs_values):.2f}〜{max(final_cfs_values):.2f}  "
            f"(n={len(final_cfs_values)})"
        )
    else:
        print("final CFS: 計測不能（全ケース評価失敗）")

    if baseline_recomputed_values:
        print(
            f"baseline_recomputed CFS: 平均 "
            f"{sum(baseline_recomputed_values) / len(baseline_recomputed_values):.2f}  "
            f"(n={len(baseline_recomputed_values)})"
        )
    else:
        print("baseline_recomputed CFS: 計測不能（output/baseline_*/ が見つかりません）")

    print("docs/eval/baseline.md 記載のオリジナル baseline 平均: 53.92")
    if final_cfs_values:
        delta_vs_doc = sum(final_cfs_values) / len(final_cfs_values) - 53.92
        print(f"final 平均 - オリジナル baseline(53.92): {delta_vs_doc:+.2f} pt")
    print("=" * 70)


def main() -> None:
    parser = argparse.ArgumentParser(description="最終評価（新パイプライン生成＋ベースライン比較、task_014）")
    parser.add_argument("--start", type=int, default=0, help="manifest.json 内の開始インデックス（0始まり）")
    parser.add_argument("--count", type=int, default=None, help="実行するケース数（省略時は末尾まで全件）")
    args = parser.parse_args()

    payload = asyncio.run(main_async(args.start, args.count))
    merged_payload = _merge_into_existing(payload["results"])
    os.makedirs(os.path.dirname(RESULTS_OUTPUT_PATH), exist_ok=True)
    with open(RESULTS_OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(merged_payload, f, ensure_ascii=False, indent=2)

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"\n[final_eval] saved to: {RESULTS_OUTPUT_PATH}")
    _print_summary(merged_payload)


if __name__ == "__main__":
    main()
