"""Tests for app.db_helpers module.

Validates DB helper functions using an in-memory SQLite session,
mocking get_session so that helpers operate against test data.
"""
import json
import uuid
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.db_helpers import (
    get_job,
    get_replication_job,
    update_job_status,
    update_replication_files,
    update_replication_metrics,
    update_replication_status,
)
from app.models import (
    Base,
    JobModel,
    JobStatus,
    ReplicationJobModel,
    ReplicationStatus,
)

PATCH_TARGET = "app.db_helpers.get_session"


@pytest_asyncio.fixture
async def helpers_db():
    """Create in-memory DB, yield a mock-ready get_session context manager."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session_maker = sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    @asynccontextmanager
    async def _get_session():
        async with async_session_maker() as session:
            yield session

    yield _get_session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


# --------------- ReplicationJob helpers ---------------


class TestGetReplicationJob:
    """get_replication_job returns None for unknown IDs."""

    @pytest.mark.asyncio
    async def test_get_replication_job_not_found(self, helpers_db):
        with patch(PATCH_TARGET, helpers_db):
            result = await get_replication_job("nonexistent-id")

        assert result is None


class TestUpdateReplicationStatus:
    """update_replication_status persists status changes."""

    @pytest.mark.asyncio
    async def test_update_replication_status(self, helpers_db):
        job_id = str(uuid.uuid4())

        # Seed a replication job
        async with helpers_db() as session:
            job = ReplicationJobModel(
                id=job_id,
                input_folder="/tmp/test",
                output_dir="/tmp/out",
                status=ReplicationStatus.PENDING,
                current_iteration=0,
            )
            session.add(job)
            await session.commit()

        with patch(PATCH_TARGET, helpers_db):
            await update_replication_status(
                job_id,
                ReplicationStatus.GENERATING,
                current_iteration=2,
                similarity_score=0.85,
            )

        # Verify persisted values
        async with helpers_db() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
            )
            updated = result.scalar_one()
            assert updated.status == ReplicationStatus.GENERATING
            assert updated.current_iteration == 2
            assert updated.similarity_score == pytest.approx(0.85)


class TestUpdateReplicationFiles:
    """update_replication_files persists file path changes."""

    @pytest.mark.asyncio
    async def test_update_replication_files(self, helpers_db):
        job_id = str(uuid.uuid4())

        # Seed a replication job
        async with helpers_db() as session:
            job = ReplicationJobModel(
                id=job_id,
                input_folder="/tmp/test",
                output_dir="/tmp/out",
                status=ReplicationStatus.PENDING,
                current_iteration=0,
            )
            session.add(job)
            await session.commit()

        with patch(PATCH_TARGET, helpers_db):
            await update_replication_files(
                job_id,
                html_filename="index.html",
                css_filename="style.css",
                js_filename="app.js",
            )

        # Verify persisted values
        async with helpers_db() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
            )
            updated = result.scalar_one()
            assert updated.html_filename == "index.html"
            assert updated.css_filename == "style.css"
            assert updated.js_filename == "app.js"


class TestUpdateReplicationMetrics:
    """update_replication_metrics persists metrics_json and derived similarity_score."""

    @pytest.mark.asyncio
    async def test_update_replication_metrics_writes_and_reads_back(self, helpers_db):
        job_id = str(uuid.uuid4())

        # Seed a replication job
        async with helpers_db() as session:
            job = ReplicationJobModel(
                id=job_id,
                input_folder="/tmp/test",
                output_dir="/tmp/out",
                status=ReplicationStatus.PENDING,
                current_iteration=0,
            )
            session.add(job)
            await session.commit()

        metrics = {
            "cfs": 0.92,
            "visual_overall": 0.95,
            "text_f1": 0.88,
            "sections": [{"index": 0, "score": 0.9}],
        }

        with patch(PATCH_TARGET, helpers_db):
            await update_replication_metrics(job_id, metrics)

        # Verify persisted values: metrics_json round-trips and cfs updates similarity_score
        async with helpers_db() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
            )
            updated = result.scalar_one()
            assert updated.metrics_json is not None
            assert json.loads(updated.metrics_json) == metrics
            assert updated.similarity_score == pytest.approx(0.92)

    @pytest.mark.asyncio
    async def test_update_replication_metrics_without_cfs_keeps_similarity_score(self, helpers_db):
        job_id = str(uuid.uuid4())

        # Seed a replication job with a pre-existing similarity_score
        async with helpers_db() as session:
            job = ReplicationJobModel(
                id=job_id,
                input_folder="/tmp/test",
                output_dir="/tmp/out",
                status=ReplicationStatus.PENDING,
                current_iteration=0,
                similarity_score=0.5,
            )
            session.add(job)
            await session.commit()

        metrics = {"cost_usd": 0.01}

        with patch(PATCH_TARGET, helpers_db):
            await update_replication_metrics(job_id, metrics)

        async with helpers_db() as session:
            result = await session.execute(
                select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
            )
            updated = result.scalar_one()
            assert json.loads(updated.metrics_json) == metrics
            # No "cfs" key in metrics -> similarity_score untouched
            assert updated.similarity_score == pytest.approx(0.5)


# --------------- Job helpers ---------------


class TestGetJob:
    """get_job returns None for unknown IDs."""

    @pytest.mark.asyncio
    async def test_get_job_not_found(self, helpers_db):
        with patch(PATCH_TARGET, helpers_db):
            result = await get_job("nonexistent-id")

        assert result is None


class TestUpdateJobStatus:
    """update_job_status persists job status and optional fields."""

    @pytest.mark.asyncio
    async def test_update_job_status(self, helpers_db):
        job_id = str(uuid.uuid4())

        # Seed a job
        async with helpers_db() as session:
            job = JobModel(
                id=job_id,
                output_dir="/tmp/out",
                status=JobStatus.PENDING,
                total_items=0,
                processed_items=0,
            )
            session.add(job)
            await session.commit()

        with patch(PATCH_TARGET, helpers_db):
            await update_job_status(
                job_id,
                JobStatus.RUNNING,
                total_items=10,
                processed_items=3,
            )

        # Verify persisted values
        async with helpers_db() as session:
            result = await session.execute(
                select(JobModel).where(JobModel.id == job_id)
            )
            updated = result.scalar_one()
            assert updated.status == JobStatus.RUNNING
            assert updated.total_items == 10
            assert updated.processed_items == 3
