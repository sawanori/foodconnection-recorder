"""GraphQL type definitions."""
from datetime import datetime
from typing import Optional

import strawberry

from app.schema.enums import JobStatusEnum, RecordStatusEnum, ReplicationStatusEnum


@strawberry.type
class Job:
    id: strawberry.ID
    job_type: str
    start_page: Optional[int]
    end_page: Optional[int]
    source_url: Optional[str]
    output_dir: str
    # JobStatusEnum is `strawberry.enum(JobStatus, ...)` assigned to a module-level
    # variable in enums.py, which mypy sees as a value rather than a type (the
    # Strawberry-recommended fix is `Annotated[JobStatus, strawberry.enum(...)]`,
    # but that would require changing enums.py's public export shape and every
    # consumer of it, which is out of scope for a behavior-preserving cleanup).
    status: JobStatusEnum  # type: ignore[valid-type]
    total_items: int
    processed_items: int
    created_at: datetime
    updated_at: datetime


@strawberry.type
class Record:
    id: strawberry.ID
    job_id: strawberry.ID
    shop_name: str
    shop_name_sanitized: str
    shop_url: Optional[str]
    detail_page_url: str
    video_filename: Optional[str]
    screenshot_filename: Optional[str]
    html_filename: Optional[str]
    # See Job.status above for why this suppression is needed.
    status: RecordStatusEnum  # type: ignore[valid-type]
    error_message: Optional[str]
    retry_count: int
    created_at: datetime
    updated_at: datetime


@strawberry.type
class ReplicationJob:
    id: strawberry.ID
    input_folder: str
    source_url: Optional[str]  # Kept for backward compatibility
    model_type: Optional[str]  # Model to use (claude/gemini)
    # See Job.status above for why this suppression is needed.
    status: ReplicationStatusEnum  # type: ignore[valid-type]
    current_iteration: int
    similarity_score: Optional[float]
    output_dir: str
    html_filename: Optional[str]
    css_filename: Optional[str]
    js_filename: Optional[str]
    error_message: Optional[str]
    warnings: Optional[str]
    metrics_json: Optional[str]
    created_at: datetime
    updated_at: datetime


@strawberry.type
class JobProgress:
    job_id: strawberry.ID
    # See Job.status above for why this suppression is needed.
    status: JobStatusEnum  # type: ignore[valid-type]
    total_items: int
    processed_items: int
    current_record: Optional[Record]
