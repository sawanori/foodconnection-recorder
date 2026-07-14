"""DB操作ヘルパー関数

schema.py / replicator_runner.py / job_runner.py からの直接DB操作を
集約し、ボイラープレートを削減する。

将来的にプロジェクトが大規模化した際は、Repository + DI パターンに昇格可能。
"""
import json
import logging
from typing import Optional, cast

from sqlalchemy import select

from app.database import get_session
from app.models import (
    JobModel,
    JobStatus,
    RecordModel,
    RecordStatus,
    ReplicationJobModel,
    ReplicationStatus,
)

logger = logging.getLogger(__name__)


# ===== ReplicationJob =====


async def get_replication_job(job_id: str) -> Optional[ReplicationJobModel]:
    """複製ジョブを取得"""
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        return cast(Optional[ReplicationJobModel], result.scalar_one_or_none())


async def update_replication_status(
    job_id: str,
    status: ReplicationStatus,
    *,
    current_iteration: Optional[int] = None,
    similarity_score: Optional[float] = None,
    error_message: Optional[str] = None,
    warnings: Optional[str] = None,
) -> None:
    """複製ジョブのステータスを更新"""
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        job.status = status
        if current_iteration is not None:
            job.current_iteration = current_iteration
        if similarity_score is not None:
            job.similarity_score = similarity_score
        if error_message is not None:
            job.error_message = error_message
        if warnings is not None:
            job.warnings = warnings
        await session.commit()


async def update_replication_metrics(job_id: str, metrics: dict) -> None:
    """複製ジョブの評価メトリクス(metrics_json)を更新する。

    metrics に "cfs" キーがあれば similarity_score も同時に更新する。
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        job.metrics_json = json.dumps(metrics)
        if "cfs" in metrics:
            job.similarity_score = metrics["cfs"]
        await session.commit()


async def update_replication_files(
    job_id: str,
    *,
    html_filename: Optional[str] = None,
    css_filename: Optional[str] = None,
    js_filename: Optional[str] = None,
) -> None:
    """複製ジョブの生成ファイルパスを更新"""
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        if html_filename is not None:
            job.html_filename = html_filename
        if css_filename is not None:
            job.css_filename = css_filename
        if js_filename is not None:
            job.js_filename = js_filename
        await session.commit()


# ===== Job =====


async def get_job(job_id: str) -> Optional[JobModel]:
    """ジョブを取得"""
    async with get_session() as session:
        result = await session.execute(
            select(JobModel).where(JobModel.id == job_id)
        )
        return cast(Optional[JobModel], result.scalar_one_or_none())


async def update_job_status(
    job_id: str,
    status: JobStatus,
    *,
    total_items: Optional[int] = None,
    processed_items: Optional[int] = None,
) -> None:
    """ジョブのステータスを更新"""
    async with get_session() as session:
        result = await session.execute(
            select(JobModel).where(JobModel.id == job_id)
        )
        job = result.scalar_one()
        job.status = status
        if total_items is not None:
            job.total_items = total_items
        if processed_items is not None:
            job.processed_items = processed_items
        await session.commit()


async def increment_job_processed(job_id: str) -> int:
    """ジョブの処理済みアイテム数をインクリメントし、新しい値を返す"""
    async with get_session() as session:
        result = await session.execute(
            select(JobModel).where(JobModel.id == job_id)
        )
        job = result.scalar_one()
        job.processed_items += 1
        await session.commit()
        return cast(int, job.processed_items)


# ===== Record =====


async def get_record(record_id: str) -> Optional[RecordModel]:
    """レコードを取得"""
    async with get_session() as session:
        result = await session.execute(
            select(RecordModel).where(RecordModel.id == record_id)
        )
        return cast(Optional[RecordModel], result.scalar_one_or_none())


async def update_record_status(
    record_id: str,
    status: RecordStatus,
    *,
    error_message: Optional[str] = None,
) -> None:
    """レコードのステータスを更新"""
    async with get_session() as session:
        result = await session.execute(
            select(RecordModel).where(RecordModel.id == record_id)
        )
        record = result.scalar_one()
        record.status = status
        if error_message is not None:
            record.error_message = error_message
        await session.commit()
