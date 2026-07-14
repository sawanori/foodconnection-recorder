"""GraphQL Query resolvers."""
import asyncio
import logging
import platform
from typing import List, Optional

import strawberry
from sqlalchemy import select

from app.database import get_session
from app.models import JobModel, RecordModel, ReplicationJobModel
from app.schema.converters import (
    job_model_to_type,
    record_model_to_type,
    replication_job_model_to_type,
)
from app.schema.types import Job, Record, ReplicationJob

logger = logging.getLogger(__name__)


@strawberry.type
class Query:
    @strawberry.field
    async def jobs(self) -> List[Job]:
        """Fetch all jobs."""
        async with get_session() as session:
            result = await session.execute(select(JobModel).order_by(JobModel.created_at.desc()))
            jobs = result.scalars().all()
            return [job_model_to_type(j) for j in jobs]

    @strawberry.field
    async def job(self, id: strawberry.ID) -> Optional[Job]:
        """Fetch a specific job."""
        async with get_session() as session:
            result = await session.execute(
                select(JobModel).where(JobModel.id == id)
            )
            job = result.scalar_one_or_none()
            return job_model_to_type(job) if job else None

    @strawberry.field
    async def records(self, job_id: strawberry.ID) -> List[Record]:
        """Fetch records for a specific job."""
        async with get_session() as session:
            result = await session.execute(
                select(RecordModel)
                .where(RecordModel.job_id == job_id)
                .order_by(RecordModel.created_at)
            )
            records = result.scalars().all()
            return [record_model_to_type(r) for r in records]

    @strawberry.field
    async def replication_jobs(self) -> List[ReplicationJob]:
        """Fetch all replication jobs."""
        async with get_session() as session:
            result = await session.execute(
                select(ReplicationJobModel).order_by(ReplicationJobModel.created_at.desc())
            )
            jobs = result.scalars().all()
            return [replication_job_model_to_type(j) for j in jobs]

    @strawberry.field
    async def replication_job(self, id: strawberry.ID) -> Optional[ReplicationJob]:
        """Fetch a specific replication job."""
        async with get_session() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == id)
            )
            job = result.scalar_one_or_none()
            return replication_job_model_to_type(job) if job else None

    @strawberry.field
    async def select_directory(self) -> Optional[str]:
        """Open a directory selection dialog via macOS Finder."""
        if platform.system() != "Darwin":
            raise ValueError("This feature is only available on macOS")

        script = '''
        tell application "Finder"
            activate
        end tell
        set selectedFolder to choose folder with prompt "Please select a destination folder"
        return POSIX path of selectedFolder
        '''

        try:
            process = await asyncio.create_subprocess_exec(
                "osascript", "-e", script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(), timeout=120
                )
            except asyncio.TimeoutError:
                process.kill()
                await process.communicate()
                error_msg = "Directory selection timed out (120 seconds)"
                logger.error(error_msg)
                raise RuntimeError(error_msg)

            stdout_text = stdout.decode().strip() if stdout else ""
            stderr_text = stderr.decode().strip() if stderr else ""

            if process.returncode == 0:
                return stdout_text if stdout_text else None
            elif process.returncode == -128 or "User canceled" in stderr_text or "cancel" in stderr_text:
                logger.info("Directory selection was cancelled")
                return None
            else:
                error_msg = stderr_text or f"osascript returned an error (returncode: {process.returncode})"
                logger.error(f"osascript error: {error_msg}")
                raise RuntimeError(f"Directory selection failed: {error_msg}")
        except RuntimeError:
            raise
        except Exception as e:
            error_msg = f"An unexpected error occurred: {str(e)}"
            logger.error(error_msg)
            raise RuntimeError(error_msg)
