"""Phase 1-3: Enum unification tests.

Tests that the Strawberry enum wrapping of models.py Enums works correctly
and that the GraphQL schema produces the same enum values as before.
"""
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, JobStatus, RecordStatus, ReplicationStatus


class TestEnumWrapping:
    """Test: strawberry.enum() wrapping of models.py Enums produces correct GraphQL types."""

    def test_job_status_enum_wraps_model_enum(self):
        """JobStatusEnum in schema should be the same type as JobStatus from models."""
        from app.schema import JobStatusEnum
        # After wrapping, JobStatusEnum should be the same object as JobStatus
        assert JobStatusEnum is JobStatus

    def test_record_status_enum_wraps_model_enum(self):
        """RecordStatusEnum in schema should be the same type as RecordStatus from models."""
        from app.schema import RecordStatusEnum
        assert RecordStatusEnum is RecordStatus

    def test_replication_status_enum_wraps_model_enum(self):
        """ReplicationStatusEnum in schema should be the same type as ReplicationStatus from models."""
        from app.schema import ReplicationStatusEnum
        assert ReplicationStatusEnum is ReplicationStatus

    def test_job_status_enum_values_preserved(self):
        """JobStatusEnum should expose the same values as the original enum."""
        from app.schema import JobStatusEnum
        assert JobStatusEnum.PENDING.value == "pending"
        assert JobStatusEnum.RUNNING.value == "running"
        assert JobStatusEnum.COMPLETED.value == "completed"
        assert JobStatusEnum.FAILED.value == "failed"

    def test_record_status_enum_values_preserved(self):
        """RecordStatusEnum should expose the same values as the original enum."""
        from app.schema import RecordStatusEnum
        assert RecordStatusEnum.PENDING.value == "pending"
        assert RecordStatusEnum.PROCESSING.value == "processing"
        assert RecordStatusEnum.SUCCESS.value == "success"
        assert RecordStatusEnum.FAILED.value == "failed"
        assert RecordStatusEnum.SKIPPED.value == "skipped"

    def test_replication_status_enum_values_preserved(self):
        """ReplicationStatusEnum should expose the same values as the original enum."""
        from app.schema import ReplicationStatusEnum
        assert ReplicationStatusEnum.PENDING.value == "pending"
        assert ReplicationStatusEnum.SCRAPING.value == "scraping"
        assert ReplicationStatusEnum.GENERATING.value == "generating"
        assert ReplicationStatusEnum.VERIFYING_1.value == "verifying_1"
        assert ReplicationStatusEnum.VERIFYING_2.value == "verifying_2"
        assert ReplicationStatusEnum.VERIFYING_3.value == "verifying_3"
        assert ReplicationStatusEnum.COMPLETED.value == "completed"
        assert ReplicationStatusEnum.COMPLETED_WITH_WARNINGS.value == "completed_with_warnings"
        assert ReplicationStatusEnum.FAILED.value == "failed"

    def test_image_generator_model_enum_unchanged(self):
        """ImageGeneratorModelEnum should remain a standalone Strawberry enum."""
        from app.schema import ImageGeneratorModelEnum
        assert ImageGeneratorModelEnum.CLAUDE.value == "claude"
        assert ImageGeneratorModelEnum.GEMINI.value == "gemini"


class TestConversionFunctions:
    """Test: conversion functions work correctly with wrapped enums."""

    def test_job_model_to_type_status_conversion(self):
        """job_model_to_type should correctly convert JobStatus to the GraphQL enum."""
        from datetime import datetime
        from unittest.mock import MagicMock

        from app.schema import job_model_to_type

        mock_job = MagicMock()
        mock_job.id = "test-id"
        mock_job.job_type = "bulk"
        mock_job.start_page = 1
        mock_job.end_page = 5
        mock_job.source_url = None
        mock_job.output_dir = "test-output"
        mock_job.status = JobStatus.PENDING
        mock_job.total_items = 10
        mock_job.processed_items = 0
        mock_job.created_at = datetime(2024, 1, 1)
        mock_job.updated_at = datetime(2024, 1, 1)

        result = job_model_to_type(mock_job)
        assert result.status == JobStatus.PENDING
        assert result.status.value == "pending"

    def test_record_model_to_type_status_conversion(self):
        """record_model_to_type should correctly convert RecordStatus to the GraphQL enum."""
        from datetime import datetime
        from unittest.mock import MagicMock

        from app.schema import record_model_to_type

        mock_record = MagicMock()
        mock_record.id = "test-id"
        mock_record.job_id = "job-id"
        mock_record.shop_name = "Test Shop"
        mock_record.shop_name_sanitized = "test-shop"
        mock_record.shop_url = "http://example.com"
        mock_record.detail_page_url = "http://example.com/detail"
        mock_record.video_filename = None
        mock_record.screenshot_filename = None
        mock_record.html_filename = None
        mock_record.status = RecordStatus.SUCCESS
        mock_record.error_message = None
        mock_record.retry_count = 0
        mock_record.created_at = datetime(2024, 1, 1)
        mock_record.updated_at = datetime(2024, 1, 1)

        result = record_model_to_type(mock_record)
        assert result.status == RecordStatus.SUCCESS
        assert result.status.value == "success"

    def test_replication_job_model_to_type_status_conversion(self):
        """replication_job_model_to_type should correctly convert ReplicationStatus to the GraphQL enum."""
        from datetime import datetime
        from unittest.mock import MagicMock

        from app.schema import replication_job_model_to_type

        mock_job = MagicMock()
        mock_job.id = "test-id"
        mock_job.input_folder = "/tmp/test"
        mock_job.source_url = None
        mock_job.model_type = "claude"
        mock_job.status = ReplicationStatus.COMPLETED_WITH_WARNINGS
        mock_job.current_iteration = 3
        mock_job.similarity_score = 0.85
        mock_job.output_dir = "test-output"
        mock_job.html_filename = "index.html"
        mock_job.css_filename = "style.css"
        mock_job.js_filename = "script.js"
        mock_job.error_message = None
        mock_job.warnings = "Some warnings"
        mock_job.created_at = datetime(2024, 1, 1)
        mock_job.updated_at = datetime(2024, 1, 1)

        result = replication_job_model_to_type(mock_job)
        assert result.status == ReplicationStatus.COMPLETED_WITH_WARNINGS
        assert result.status.value == "completed_with_warnings"


class TestGraphQLSchemaEnumNames:
    """Test: GraphQL schema produces correct enum type names and values."""

    @pytest_asyncio.fixture
    async def test_db_session_factory(self):
        """Create an in-memory database and return a session factory."""
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async_session_maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        @asynccontextmanager
        async def _get_session():
            async with async_session_maker() as session:
                yield session

        yield _get_session

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    @pytest.mark.asyncio
    async def test_schema_introspection_job_status_enum(self, test_db_session_factory):
        """GraphQL introspection should show JobStatusEnum with correct values."""
        from app.schema import schema

        query = """
        {
            __type(name: "JobStatusEnum") {
                name
                enumValues {
                    name
                }
            }
        }
        """
        with patch("app.schema.queries.get_session", test_db_session_factory):
            result = await schema.execute(query)

        assert result.errors is None
        enum_type = result.data["__type"]
        assert enum_type["name"] == "JobStatusEnum"
        enum_values = {v["name"] for v in enum_type["enumValues"]}
        assert enum_values == {"PENDING", "RUNNING", "COMPLETED", "FAILED"}

    @pytest.mark.asyncio
    async def test_schema_introspection_record_status_enum(self, test_db_session_factory):
        """GraphQL introspection should show RecordStatusEnum with correct values."""
        from app.schema import schema

        query = """
        {
            __type(name: "RecordStatusEnum") {
                name
                enumValues {
                    name
                }
            }
        }
        """
        with patch("app.schema.queries.get_session", test_db_session_factory):
            result = await schema.execute(query)

        assert result.errors is None
        enum_type = result.data["__type"]
        assert enum_type["name"] == "RecordStatusEnum"
        enum_values = {v["name"] for v in enum_type["enumValues"]}
        assert enum_values == {"PENDING", "PROCESSING", "SUCCESS", "FAILED", "SKIPPED"}

    @pytest.mark.asyncio
    async def test_schema_introspection_replication_status_enum(self, test_db_session_factory):
        """GraphQL introspection should show ReplicationStatusEnum with correct values."""
        from app.schema import schema

        query = """
        {
            __type(name: "ReplicationStatusEnum") {
                name
                enumValues {
                    name
                }
            }
        }
        """
        with patch("app.schema.queries.get_session", test_db_session_factory):
            result = await schema.execute(query)

        assert result.errors is None
        enum_type = result.data["__type"]
        assert enum_type["name"] == "ReplicationStatusEnum"
        enum_values = {v["name"] for v in enum_type["enumValues"]}
        assert enum_values == {
            "PENDING", "SCRAPING", "GENERATING",
            "VERIFYING_1", "VERIFYING_2", "VERIFYING_3",
            "COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED"
        }

    @pytest.mark.asyncio
    async def test_job_creation_returns_correct_enum_value(self, test_db_session_factory):
        """createJob mutation should return status as the correct enum string."""
        from app.schema import schema

        mutation = """
        mutation {
            createJob(input: { startPage: 1, endPage: 3, outputDir: "test-output" }) {
                id
                status
            }
        }
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is None
        assert result.data["createJob"]["status"] == "PENDING"
