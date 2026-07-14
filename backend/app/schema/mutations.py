"""GraphQL Mutation resolvers."""
import logging
import uuid
from datetime import datetime

import strawberry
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
from app.schema.converters import (
    job_model_to_type,
    record_model_to_type,
    replication_job_model_to_type,
)
from app.schema.inputs import CreateJobInput, CreateReplicationJobInput, CreateSingleUrlJobInput
from app.schema.types import Job, Record, ReplicationJob
from app.schema.validators import validate_dir_name, validate_path_allowed
from app.services.job_runner import JobRunner
from app.services.pubsub import publish_job_progress
from app.services.replicator.file_resolver import find_png_files
from app.services.replicator_runner import ReplicatorRunner
from app.task_utils import create_background_task

logger = logging.getLogger(__name__)


@strawberry.type
class Mutation:
    @strawberry.mutation
    async def create_job(self, input: CreateJobInput) -> Job:
        """Create a bulk job."""
        # Validation
        if input.start_page < 1:
            raise ValueError("start_page must be >= 1")
        if input.end_page < input.start_page:
            raise ValueError("end_page must be >= start_page")
        if not validate_dir_name(input.output_dir):
            raise ValueError("Invalid output_dir name. Only alphanumeric, hyphen, and underscore are allowed.")
        validate_path_allowed(input.output_dir, "output_dir")

        # Create job
        async with get_session() as session:
            job = JobModel(
                id=str(uuid.uuid4()),
                job_type="bulk",
                start_page=input.start_page,
                end_page=input.end_page,
                output_dir=input.output_dir,
                status=JobStatus.PENDING,
                total_items=0,
                processed_items=0,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job_model_to_type(job)

    @strawberry.mutation
    async def create_single_url_job(self, input: CreateSingleUrlJobInput) -> Job:
        """Create a single URL job."""
        # Validation
        if not input.url.startswith(("http://", "https://")):
            raise ValueError("Invalid URL. Must start with http:// or https://")
        if not validate_dir_name(input.output_dir):
            raise ValueError("Invalid output_dir name. Only alphanumeric, hyphen, and underscore are allowed.")
        validate_path_allowed(input.output_dir, "output_dir")

        # Create job
        async with get_session() as session:
            job = JobModel(
                id=str(uuid.uuid4()),
                job_type="single",
                source_url=input.url,
                output_dir=input.output_dir,
                status=JobStatus.PENDING,
                total_items=1,
                processed_items=0,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job_model_to_type(job)

    @strawberry.mutation
    async def start_job(self, id: strawberry.ID) -> Job:
        """Start a job - launch JobRunner in background."""
        async with get_session() as session:
            result = await session.execute(
                select(JobModel).where(JobModel.id == id)
            )
            job = result.scalar_one()

            # Status check
            if job.status != JobStatus.PENDING:
                raise ValueError(f"Job {id} is not in PENDING status")

            job.status = JobStatus.RUNNING
            await session.commit()
            await session.refresh(job)

            # Publish progress
            await publish_job_progress(id, {
                "job_id": id,
                "status": job.status.value,
                "total_items": job.total_items,
                "processed_items": job.processed_items,
            })

            # Run JobRunner in background
            runner = JobRunner()
            create_background_task(runner.run(id), name=f"job-{id}")

            return job_model_to_type(job)

    @strawberry.mutation
    async def stop_job(self, id: strawberry.ID) -> Job:
        """Stop a job."""
        async with get_session() as session:
            result = await session.execute(
                select(JobModel).where(JobModel.id == id)
            )
            job = result.scalar_one()
            return job_model_to_type(job)

    @strawberry.mutation
    async def retry_record(self, id: strawberry.ID) -> Record:
        """Retry a failed record."""
        async with get_session() as session:
            result = await session.execute(
                select(RecordModel).where(RecordModel.id == id)
            )
            record = result.scalar_one()
            record.status = RecordStatus.PENDING
            record.retry_count = 0
            record.error_message = None
            await session.commit()
            await session.refresh(record)
            return record_model_to_type(record)

    @strawberry.mutation
    async def create_replication_job(self, input: CreateReplicationJobInput) -> ReplicationJob:
        """Create a replication job (folder-based)."""
        import os

        # Validation
        if not input.input_folder:
            raise ValueError("input_folder is required")
        if not os.path.isdir(input.input_folder):
            raise ValueError(f"Input folder does not exist: {input.input_folder}")
        validate_path_allowed(input.input_folder, "input_folder")

        # Check for .png files using shared search function
        png_files = find_png_files(input.input_folder)
        if not png_files:
            raise ValueError(
                f"No PNG files found in: {input.input_folder}\n"
                f"Searched: screenshots/, root, and subdirectories"
            )

        if not input.output_dir:
            raise ValueError("output_dir is required")
        if not validate_dir_name(input.output_dir):
            raise ValueError("Invalid output_dir name. Only alphanumeric, hyphen, and underscore are allowed.")
        validate_path_allowed(input.output_dir, "output_dir")

        # Validate source_url scheme
        if input.source_url:
            if not input.source_url.startswith(("http://", "https://")):
                raise ValueError("Invalid source_url. Must start with http:// or https://")

        # Determine model type
        model_type = input.model.value if input.model else "claude"

        # Create job
        async with get_session() as session:
            job = ReplicationJobModel(
                id=str(uuid.uuid4()),
                input_folder=input.input_folder,
                output_dir=input.output_dir,
                model_type=model_type,
                source_url=input.source_url,
                status=ReplicationStatus.PENDING,
                current_iteration=0,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return replication_job_model_to_type(job)

    @strawberry.mutation
    async def start_replication(self, id: strawberry.ID) -> ReplicationJob:
        """Start a replication job - launch ReplicatorRunner in background."""
        async with get_session() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == id)
            )
            job = result.scalar_one()

            # Status check
            if job.status != ReplicationStatus.PENDING:
                raise ValueError(f"Replication job {id} is not in PENDING status")

            # Get model type
            model_type = job.model_type or "claude"

            # Run ReplicatorRunner in background
            runner = ReplicatorRunner(model_type=model_type)
            create_background_task(runner.run(id), name=f"replication-{id}")

            return replication_job_model_to_type(job)

    @strawberry.mutation
    async def refine_with_url(self, id: strawberry.ID) -> ReplicationJob:
        """Refine with URL information (post-generation refinement)."""
        async with get_session() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == id)
            )
            job = result.scalar_one()

            # Status check
            if job.status not in [ReplicationStatus.COMPLETED, ReplicationStatus.COMPLETED_WITH_WARNINGS]:
                raise ValueError(f"Replication job {id} is not completed yet")

            # Get model type
            model_type = job.model_type or "claude"

            # Execute refinement
            runner = ReplicatorRunner(model_type=model_type)
            success = await runner.post_generation_url_refinement(id)

            if success:
                job.updated_at = datetime.now()
                await session.commit()
                await session.refresh(job)

            return replication_job_model_to_type(job)
