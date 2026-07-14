"""Phase 0-2: GraphQL integration tests.

Tests the GraphQL schema queries and mutations through the Strawberry schema
with an in-memory SQLite database.
"""
import uuid
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, ReplicationJobModel, ReplicationStatus
from app.schema import schema


@pytest_asyncio.fixture
async def test_db_session_factory():
    """Create an in-memory database and return a session factory.

    Sets up the database schema, yields a session factory function,
    then tears everything down.
    """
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


class TestQueryJobsEmpty:
    """Test: jobs query returns empty list when no jobs exist."""

    @pytest.mark.asyncio
    async def test_query_jobs_empty(self, test_db_session_factory):
        """jobs query should return an empty list when no jobs exist in the database."""
        with patch("app.schema.queries.get_session", test_db_session_factory):
            result = await schema.execute("{ jobs { id status } }")

        assert result.errors is None
        assert result.data is not None
        assert result.data["jobs"] == []


class TestQueryReplicationJobsEmpty:
    """Test: replicationJobs query returns empty list when no replication jobs exist."""

    @pytest.mark.asyncio
    async def test_query_replication_jobs_empty(self, test_db_session_factory):
        """replicationJobs query should return an empty list when no replication jobs exist."""
        with patch("app.schema.queries.get_session", test_db_session_factory):
            result = await schema.execute("{ replicationJobs { id status } }")

        assert result.errors is None
        assert result.data is not None
        assert result.data["replicationJobs"] == []


class TestQueryReplicationJobMetricsJson:
    """Test: replicationJob query exposes metricsJson, null until metrics are recorded."""

    @pytest.mark.asyncio
    async def test_replication_job_metrics_json_null_by_default(self, test_db_session_factory):
        """A replication job with no recorded metrics should return metricsJson: null."""
        job_id = str(uuid.uuid4())

        async with test_db_session_factory() as session:
            job = ReplicationJobModel(
                id=job_id,
                input_folder="/tmp/test",
                output_dir="/tmp/out",
                status=ReplicationStatus.PENDING,
                current_iteration=0,
            )
            session.add(job)
            await session.commit()

        query = f'{{ replicationJob(id: "{job_id}") {{ id metricsJson }} }}'
        with patch("app.schema.queries.get_session", test_db_session_factory):
            result = await schema.execute(query)

        assert result.errors is None
        assert result.data is not None
        job_data = result.data["replicationJob"]
        assert job_data["id"] == job_id
        assert job_data["metricsJson"] is None


class TestCreateJobValidation:
    """Test: createJob mutation validates input parameters."""

    @pytest.mark.asyncio
    async def test_start_page_less_than_one(self, test_db_session_factory):
        """createJob should reject start_page < 1."""
        mutation = """
        mutation {
            createJob(input: { startPage: 0, endPage: 5, outputDir: "test-output" }) {
                id
            }
        }
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is not None
        assert len(result.errors) > 0
        error_message = str(result.errors[0])
        assert "start_page must be >= 1" in error_message

    @pytest.mark.asyncio
    async def test_end_page_less_than_start_page(self, test_db_session_factory):
        """createJob should reject end_page < start_page."""
        mutation = """
        mutation {
            createJob(input: { startPage: 5, endPage: 3, outputDir: "test-output" }) {
                id
            }
        }
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is not None
        assert len(result.errors) > 0
        error_message = str(result.errors[0])
        assert "end_page must be >= start_page" in error_message

    @pytest.mark.asyncio
    async def test_valid_job_creation(self, test_db_session_factory):
        """createJob should succeed with valid input parameters."""
        mutation = """
        mutation {
            createJob(input: { startPage: 1, endPage: 5, outputDir: "test-output" }) {
                id
                status
                startPage
                endPage
            }
        }
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is None
        assert result.data is not None
        job = result.data["createJob"]
        assert job["status"] == "PENDING"
        assert job["startPage"] == 1
        assert job["endPage"] == 5


class TestCreateReplicationJobValidation:
    """Test: createReplicationJob mutation validates input parameters."""

    @pytest.mark.asyncio
    async def test_input_folder_not_exists(self, test_db_session_factory):
        """createReplicationJob should reject a non-existent input_folder."""
        mutation = """
        mutation {
            createReplicationJob(input: {
                inputFolder: "/nonexistent/path/that/does/not/exist"
                outputDir: "test-output"
            }) {
                id
            }
        }
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is not None
        assert len(result.errors) > 0
        error_message = str(result.errors[0])
        assert "Input folder does not exist" in error_message

    @pytest.mark.asyncio
    async def test_empty_input_folder(self, test_db_session_factory):
        """createReplicationJob should reject an empty input_folder."""
        mutation = """
        mutation {
            createReplicationJob(input: {
                inputFolder: ""
                outputDir: "test-output"
            }) {
                id
            }
        }
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is not None
        assert len(result.errors) > 0
        error_message = str(result.errors[0])
        assert "input_folder is required" in error_message

    @pytest.mark.asyncio
    async def test_valid_replication_job_creation(self, test_db_session_factory, sample_png_dir):
        """createReplicationJob should succeed with valid input containing PNG files."""
        mutation = f"""
        mutation {{
            createReplicationJob(input: {{
                inputFolder: "{sample_png_dir}"
                outputDir: "test-output"
            }}) {{
                id
                status
                inputFolder
            }}
        }}
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is None
        assert result.data is not None
        job = result.data["createReplicationJob"]
        assert job["status"] == "PENDING"
        assert job["inputFolder"] == sample_png_dir

    @pytest.mark.asyncio
    async def test_created_replication_job_metrics_json_is_null(
        self, test_db_session_factory, sample_png_dir
    ):
        """A freshly created replicationJob should expose metricsJson as null."""
        mutation = f"""
        mutation {{
            createReplicationJob(input: {{
                inputFolder: "{sample_png_dir}"
                outputDir: "test-output"
            }}) {{
                id
                metricsJson
            }}
        }}
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is None
        assert result.data is not None
        job = result.data["createReplicationJob"]
        assert job["metricsJson"] is None

    @pytest.mark.asyncio
    async def test_no_png_files_in_folder(self, test_db_session_factory, tmp_output_dir):
        """createReplicationJob should reject a folder with no PNG files."""
        mutation = f"""
        mutation {{
            createReplicationJob(input: {{
                inputFolder: "{tmp_output_dir}"
                outputDir: "test-output"
            }}) {{
                id
            }}
        }}
        """
        with patch("app.schema.mutations.get_session", test_db_session_factory):
            result = await schema.execute(mutation)

        assert result.errors is not None
        assert len(result.errors) > 0
        error_message = str(result.errors[0])
        assert "No PNG files found" in error_message


class TestSelectDirectoryNonMac:
    """Test: selectDirectory raises error on non-macOS platforms."""

    @pytest.mark.asyncio
    async def test_select_directory_non_mac(self):
        """selectDirectory should raise an error when not on macOS."""
        with patch("app.schema.queries.platform") as mock_platform:
            mock_platform.system.return_value = "Linux"
            result = await schema.execute("{ selectDirectory }")

        assert result.errors is not None
        assert len(result.errors) > 0
        error_message = str(result.errors[0])
        assert "macOS" in error_message
