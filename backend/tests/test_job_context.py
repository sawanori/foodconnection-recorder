"""Tests for JobContext and ImageContext dataclasses and DB session consolidation.

Verifies that:
1. JobContext and ImageContext dataclasses are importable and correct
2. _update_status delegates to db_helpers.update_replication_status
3. _save_files uses db_helpers for DB operations
4. Existing public API and import paths remain unchanged
"""
import inspect
from dataclasses import fields


class TestJobContextDataclass:
    """Verify JobContext dataclass structure and defaults."""

    def test_job_context_importable(self):
        """JobContext can be imported from replicator_runner."""
        from app.services.replicator_runner import JobContext
        assert JobContext is not None

    def test_job_context_is_dataclass(self):
        """JobContext is a dataclass."""
        from app.services.replicator_runner import JobContext
        assert hasattr(JobContext, '__dataclass_fields__')

    def test_job_context_required_fields(self):
        """JobContext has the required fields: job_id, input_folder, output_dir, model_type."""
        from app.services.replicator_runner import JobContext
        field_names = [f.name for f in fields(JobContext)]
        assert 'job_id' in field_names
        assert 'input_folder' in field_names
        assert 'output_dir' in field_names
        assert 'model_type' in field_names

    def test_job_context_optional_fields_with_defaults(self):
        """JobContext has optional fields with correct defaults."""
        from app.services.replicator_runner import JobContext
        ctx = JobContext(
            job_id="test-123",
            input_folder="/tmp/input",
            output_dir="/tmp/output",
            model_type="claude",
        )
        assert ctx.source_url is None
        assert ctx.current_iteration == 0

    def test_job_context_all_fields(self):
        """JobContext can be created with all fields."""
        from app.services.replicator_runner import JobContext
        ctx = JobContext(
            job_id="test-456",
            input_folder="/data/input",
            output_dir="/data/output",
            model_type="gemini",
            source_url="https://example.com",
            current_iteration=3,
        )
        assert ctx.job_id == "test-456"
        assert ctx.input_folder == "/data/input"
        assert ctx.output_dir == "/data/output"
        assert ctx.model_type == "gemini"
        assert ctx.source_url == "https://example.com"
        assert ctx.current_iteration == 3


class TestImageContextDataclass:
    """Verify ImageContext dataclass structure and defaults."""

    def test_image_context_importable(self):
        """ImageContext can be imported from replicator_runner."""
        from app.services.replicator_runner import ImageContext
        assert ImageContext is not None

    def test_image_context_is_dataclass(self):
        """ImageContext is a dataclass."""
        from app.services.replicator_runner import ImageContext
        assert hasattr(ImageContext, '__dataclass_fields__')

    def test_image_context_required_fields(self):
        """ImageContext has the required fields: path, width, height, is_full_page."""
        from app.services.replicator_runner import ImageContext
        field_names = [f.name for f in fields(ImageContext)]
        assert 'path' in field_names
        assert 'width' in field_names
        assert 'height' in field_names
        assert 'is_full_page' in field_names

    def test_image_context_creation(self):
        """ImageContext can be created with all fields."""
        from app.services.replicator_runner import ImageContext
        ctx = ImageContext(
            path="/tmp/screenshot.png",
            width=1366,
            height=768,
            is_full_page=False,
        )
        assert ctx.path == "/tmp/screenshot.png"
        assert ctx.width == 1366
        assert ctx.height == 768
        assert ctx.is_full_page is False

    def test_image_context_full_page(self):
        """ImageContext correctly represents a full-page screenshot."""
        from app.services.replicator_runner import ImageContext
        ctx = ImageContext(
            path="/tmp/full_page.png",
            width=1366,
            height=5000,
            is_full_page=True,
        )
        assert ctx.is_full_page is True
        assert ctx.height > ctx.width * 2.5


class TestDBHelpersDelegation:
    """Verify that replicator_runner delegates DB operations to db_helpers."""

    def test_runner_imports_db_helpers(self):
        """replicator_runner imports from db_helpers module."""
        import app.services.replicator_runner as mod
        source = inspect.getsource(mod)
        assert 'from app.db_helpers import' in source or 'from app import db_helpers' in source

    def test_save_files_no_direct_get_session_for_read(self):
        """_save_files should not use get_session + select for reading job info.

        It should use db_helpers.get_replication_job instead.
        The only acceptable get_session usage would be for file-path update,
        but that should also use db_helpers.update_replication_files.
        """
        import app.services.replicator_runner as mod
        source = inspect.getsource(mod._save_files_impl) if hasattr(mod, '_save_files_impl') else inspect.getsource(mod.ReplicatorRunner._save_files)
        # Should not contain direct session usage for select queries
        # After refactoring, _save_files should use db_helpers
        assert 'get_session' not in source, "_save_files should delegate DB ops to db_helpers"

    def test_update_status_delegates_to_db_helpers(self):
        """_update_status should delegate to db_helpers.update_replication_status."""
        import app.services.replicator_runner as mod
        source = inspect.getsource(mod.ReplicatorRunner._update_status)
        assert 'update_replication_status' in source, "_update_status should use db_helpers.update_replication_status"


class TestPublicAPIPreserved:
    """Verify the public API is unchanged after refactoring."""

    def test_replicator_runner_importable(self):
        """ReplicatorRunner can be imported from the expected path."""
        from app.services.replicator_runner import ReplicatorRunner
        assert ReplicatorRunner is not None

    def test_run_method_is_async(self):
        """ReplicatorRunner.run is an async method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert inspect.iscoroutinefunction(ReplicatorRunner.run)

    def test_execute_method_is_async(self):
        """ReplicatorRunner._execute is an async method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert inspect.iscoroutinefunction(ReplicatorRunner._execute)

    def test_save_files_method_is_async(self):
        """ReplicatorRunner._save_files is an async method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert inspect.iscoroutinefunction(ReplicatorRunner._save_files)

    def test_update_status_method_is_async(self):
        """ReplicatorRunner._update_status is an async method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert inspect.iscoroutinefunction(ReplicatorRunner._update_status)

    def test_post_generation_url_refinement_is_async(self):
        """ReplicatorRunner.post_generation_url_refinement is an async method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert inspect.iscoroutinefunction(ReplicatorRunner.post_generation_url_refinement)
