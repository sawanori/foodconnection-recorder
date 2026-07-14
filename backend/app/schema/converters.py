"""Model-to-GraphQL-type conversion functions."""
from datetime import datetime
from typing import Optional, cast

import strawberry

from app.models import JobModel, RecordModel, ReplicationJobModel
from app.schema.types import Job, Record, ReplicationJob

# NOTE: app/models.py uses SQLAlchemy's legacy `Column(...)` declarative style,
# which does not expose precise instance-attribute types to mypy: accessing e.g.
# `job.id` is statically inferred as `Column[str]` even though the runtime value
# is already a plain `str`. `cast()` is a no-op at runtime (pure static-typing
# hint), so it corrects mypy's view without altering any converted value.


def job_model_to_type(job: JobModel) -> Job:
    """Convert a JobModel to its GraphQL type."""
    return Job(
        id=cast(strawberry.ID, job.id),
        job_type=cast(str, job.job_type),
        start_page=cast(Optional[int], job.start_page),
        end_page=cast(Optional[int], job.end_page),
        source_url=cast(Optional[str], job.source_url),
        output_dir=cast(str, job.output_dir),
        status=job.status,
        total_items=cast(int, job.total_items),
        processed_items=cast(int, job.processed_items),
        created_at=cast(datetime, job.created_at),
        updated_at=cast(datetime, job.updated_at),
    )


def record_model_to_type(record: RecordModel) -> Record:
    """Convert a RecordModel to its GraphQL type."""
    return Record(
        id=cast(strawberry.ID, record.id),
        job_id=cast(strawberry.ID, record.job_id),
        shop_name=cast(str, record.shop_name or ""),
        shop_name_sanitized=cast(str, record.shop_name_sanitized or ""),
        shop_url=cast(Optional[str], record.shop_url),
        detail_page_url=cast(str, record.detail_page_url),
        video_filename=cast(Optional[str], record.video_filename),
        screenshot_filename=cast(Optional[str], record.screenshot_filename),
        html_filename=cast(Optional[str], record.html_filename),
        status=record.status,
        error_message=cast(Optional[str], record.error_message),
        retry_count=cast(int, record.retry_count),
        created_at=cast(datetime, record.created_at),
        updated_at=cast(datetime, record.updated_at),
    )


def replication_job_model_to_type(job: ReplicationJobModel) -> ReplicationJob:
    """Convert a ReplicationJobModel to its GraphQL type."""
    return ReplicationJob(
        id=cast(strawberry.ID, job.id),
        input_folder=cast(str, job.input_folder),
        source_url=cast(Optional[str], job.source_url),
        model_type=cast(Optional[str], job.model_type),
        status=job.status,
        current_iteration=cast(int, job.current_iteration),
        similarity_score=cast(Optional[float], job.similarity_score),
        output_dir=cast(str, job.output_dir),
        html_filename=cast(Optional[str], job.html_filename),
        css_filename=cast(Optional[str], job.css_filename),
        js_filename=cast(Optional[str], job.js_filename),
        error_message=cast(Optional[str], job.error_message),
        warnings=cast(Optional[str], job.warnings),
        metrics_json=cast(Optional[str], job.metrics_json),
        created_at=cast(datetime, job.created_at),
        updated_at=cast(datetime, job.updated_at),
    )
