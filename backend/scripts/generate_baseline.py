#!/usr/bin/env python3
"""
ベースライン生成 CLI（task_002）

docs/eval/golden/manifest.json の各ケースについて:
  1. ReplicationJobModel を直接作成（サーバー起動不要）
  2. ReplicatorRunner._execute() をヘッドレスで await 実行（現行パイプラインそのまま）
  3. 所要時間・使用モデル・成否を記録
  4. 失敗時はリトライを1回まで行い、それでも失敗ならエラーを記録して次のケースへ進む

backend/ を CWD として実行することを想定（DATABASE_URL は相対パスのため）:

  cd backend && python scripts/generate_baseline.py             # 全ケース
  cd backend && python scripts/generate_baseline.py --case NAME # 1ケースのみ

結果は docs/eval/baseline_generation_log.json に保存する（--case 実行時は
既存ログへ当該ケースの結果をマージする）。
このスクリプトは backend/app/ 配下のコードを一切変更しない（読み取り専用で利用するのみ）。
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, timezone

_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

_REPO_ROOT = os.path.dirname(_BACKEND_ROOT)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("generate_baseline")

GOLDEN_MANIFEST_PATH = os.path.join(_REPO_ROOT, "docs", "eval", "golden", "manifest.json")
LOG_OUTPUT_PATH = os.path.join(_REPO_ROOT, "docs", "eval", "baseline_generation_log.json")

MAX_RETRIES_PER_CASE = 1  # 初回失敗後、最大1回まで再試行


def _resolve(manifest_dir: str, p: str | None) -> str | None:
    if not p:
        return None
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(manifest_dir, p))


async def _run_one_case(case: dict, manifest_dir: str) -> dict:
    """1ケースをヘッドレス実行し、結果レコードを返す。"""
    from sqlalchemy import select

    from app.config import settings
    from app.database import get_session
    from app.models import ReplicationJobModel, ReplicationStatus
    from app.services.replicator_runner import ReplicatorRunner

    name = case["name"]
    input_folder = _resolve(manifest_dir, case["input_folder"])
    generated_dir_abs = _resolve(manifest_dir, case["generated_dir"])

    if not input_folder or not os.path.isdir(input_folder):
        return {"name": name, "success": False, "error": f"input_folder not found: {input_folder}"}

    os.makedirs(generated_dir_abs, exist_ok=True)

    attempt = 0
    last_error = None
    while attempt <= MAX_RETRIES_PER_CASE:
        attempt += 1
        job_id = str(uuid.uuid4())
        model_type = settings.IMAGE_GENERATOR_MODEL  # "claude"（config既定値。日付付きモデルIDはgeneratorが内部で保持）

        async with get_session() as session:
            job = ReplicationJobModel(
                id=job_id,
                input_folder=input_folder,
                output_dir=generated_dir_abs,  # 絶対パスを直接渡す（ReplicatorRunnerはos.path.abspathを通すのみ）
                model_type=model_type,
                source_url=None,
                status=ReplicationStatus.PENDING,
                current_iteration=0,
            )
            session.add(job)
            await session.commit()

        logger.info("[%s] attempt %d/%d: job_id=%s", name, attempt, MAX_RETRIES_PER_CASE + 1, job_id)

        runner = ReplicatorRunner(model_type=model_type)
        used_model_name = runner.image_generator.get_model_name()

        start = time.time()
        try:
            await runner._execute(job_id)  # noqa: SLF001 - ヘッドレス実行のため直接呼び出し（テスト専用スクリプト）
        except Exception as e:  # noqa: BLE001 - 1ケース失敗で全体を止めない
            elapsed = time.time() - start
            last_error = f"_execute raised: {e}"
            logger.error("[%s] attempt %d failed with exception: %s", name, attempt, e)
            if attempt <= MAX_RETRIES_PER_CASE:
                continue
            return {
                "name": name,
                "success": False,
                "error": last_error,
                "elapsed_sec": round(elapsed, 1),
                "attempts": attempt,
                "model": used_model_name,
            }

        elapsed = time.time() - start

        async with get_session() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
            )
            job_after = result.scalar_one()
            final_status = job_after.status.value
            error_message = job_after.error_message
            warnings = job_after.warnings

        index_html_path = os.path.join(generated_dir_abs, "index.html")
        html_exists = os.path.exists(index_html_path)

        success = final_status in ("completed", "completed_with_warnings") and html_exists

        record = {
            "name": name,
            "success": success,
            "status": final_status,
            "error": error_message,
            "warnings": warnings,
            "elapsed_sec": round(elapsed, 1),
            "attempts": attempt,
            "model": used_model_name,
            "job_id": job_id,
            "generated_dir": generated_dir_abs,
        }

        if success:
            logger.info("[%s] SUCCESS in %.1fs (status=%s)", name, elapsed, final_status)
            return record

        last_error = error_message or f"status={final_status}, html_exists={html_exists}"
        logger.warning("[%s] attempt %d did not succeed: %s", name, attempt, last_error)
        if attempt <= MAX_RETRIES_PER_CASE:
            continue
        return record

    # 理論上到達しないが保険。
    return {"name": name, "success": False, "error": last_error or "unknown failure"}


async def main_async(case_filter: str | None) -> dict:
    if not os.path.exists(GOLDEN_MANIFEST_PATH):
        print(f"[generate_baseline] manifest not found: {GOLDEN_MANIFEST_PATH}", file=sys.stderr)
        sys.exit(1)

    with open(GOLDEN_MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)

    manifest_dir = os.path.dirname(GOLDEN_MANIFEST_PATH)
    cases = manifest.get("cases", [])
    if case_filter:
        cases = [c for c in cases if c.get("name") == case_filter]
        if not cases:
            print(f"[generate_baseline] case not found in manifest: {case_filter}", file=sys.stderr)
            sys.exit(1)

    results = []
    for case in cases:
        record = await _run_one_case(case, manifest_dir)
        results.append(record)

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "case_count": len(results),
        "success_count": sum(1 for r in results if r.get("success")),
        "results": results,
    }
    return payload


def _merge_into_log(new_results: list[dict]) -> dict:
    """既存ログへケース単位でマージした payload を返す。"""
    existing_results: list[dict] = []
    if os.path.exists(LOG_OUTPUT_PATH):
        try:
            with open(LOG_OUTPUT_PATH, encoding="utf-8") as f:
                existing_results = json.load(f).get("results", [])
        except (json.JSONDecodeError, OSError):
            existing_results = []

    by_name = {r.get("name"): r for r in existing_results}
    for r in new_results:
        by_name[r.get("name")] = r
    merged = list(by_name.values())
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "case_count": len(merged),
        "success_count": sum(1 for r in merged if r.get("success")),
        "results": merged,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="ベースライン生成（現行パイプラインのヘッドレス実行）")
    parser.add_argument("--case", help="manifest.json 内の単一ケース名（省略時は全ケース）")
    args = parser.parse_args()

    payload = asyncio.run(main_async(args.case))
    merged_payload = _merge_into_log(payload["results"])
    os.makedirs(os.path.dirname(LOG_OUTPUT_PATH), exist_ok=True)
    with open(LOG_OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(merged_payload, f, ensure_ascii=False, indent=2)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"\n[generate_baseline] saved to: {LOG_OUTPUT_PATH}")


if __name__ == "__main__":
    main()
