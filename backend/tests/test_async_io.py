"""Tests for Phase 2-2: Async I/O conversions.

Verifies that synchronous I/O operations in async methods have been
properly converted to non-blocking alternatives (aiofiles, asyncio.to_thread,
asyncio.create_subprocess_exec).
"""
import inspect
import os
from unittest.mock import AsyncMock, patch

import pytest


class TestFileResolverAsyncIO:
    """Verify file_resolver.py uses aiofiles for file I/O in async functions."""

    def test_read_html_file_is_async(self):
        """read_html_file should be an async function."""
        from app.services.replicator.file_resolver import read_html_file
        assert inspect.iscoroutinefunction(read_html_file)

    def test_read_url_file_is_async(self):
        """read_url_file should be an async function."""
        from app.services.replicator.file_resolver import read_url_file
        assert inspect.iscoroutinefunction(read_url_file)

    def test_file_resolver_imports_aiofiles(self):
        """file_resolver module should import aiofiles."""
        import app.services.replicator.file_resolver as mod
        source = inspect.getsource(mod)
        assert "import aiofiles" in source

    def test_read_html_file_uses_aiofiles(self):
        """read_html_file should use aiofiles.open, not synchronous open."""
        from app.services.replicator.file_resolver import read_html_file
        source = inspect.getsource(read_html_file)
        assert "aiofiles.open" in source
        # Should not have bare 'with open(' (sync pattern)
        lines = source.split("\n")
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("with open(") or stripped.startswith("with  open("):
                pytest.fail(f"Found synchronous open() in read_html_file: {stripped}")

    def test_read_url_file_uses_aiofiles(self):
        """read_url_file should use aiofiles.open, not synchronous open."""
        from app.services.replicator.file_resolver import read_url_file
        source = inspect.getsource(read_url_file)
        assert "aiofiles.open" in source
        lines = source.split("\n")
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("with open(") or stripped.startswith("with  open("):
                pytest.fail(f"Found synchronous open() in read_url_file: {stripped}")


class TestReplicatorRunnerAsyncIO:
    """Verify replicator_runner.py uses async I/O."""

    def test_runner_imports_aiofiles(self):
        """replicator_runner module should import aiofiles."""
        import app.services.replicator_runner as mod
        source = inspect.getsource(mod)
        assert "import aiofiles" in source

    def test_save_files_uses_aiofiles(self):
        """_save_files should use aiofiles.open for writing files."""
        from app.services.replicator_runner import ReplicatorRunner
        source = inspect.getsource(ReplicatorRunner._save_files)
        assert "aiofiles.open" in source
        lines = source.split("\n")
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("with open("):
                pytest.fail(f"Found synchronous open() in _save_files: {stripped}")

    def test_execute_uses_async_image_open(self):
        """_execute should use asyncio.to_thread for Image.open."""
        from app.services.replicator_runner import ReplicatorRunner
        source = inspect.getsource(ReplicatorRunner._execute)
        assert "asyncio.to_thread" in source
        # Should not have direct Image.open (without to_thread wrapping)
        assert "Image.open(image_path)" not in source.replace(
            "asyncio.to_thread(Image.open, image_path)", ""
        )

    def test_generate_from_image_uses_async_image_open(self):
        """_generate_from_image should use asyncio.to_thread for Image.open."""
        from app.services.replicator_runner import ReplicatorRunner
        source = inspect.getsource(ReplicatorRunner._generate_from_image)
        assert "asyncio.to_thread(Image.open" in source

    def test_generate_multi_section_uses_async_image_open(self):
        """_generate_multi_section should use asyncio.to_thread for image loading."""
        from app.services.replicator_runner import ReplicatorRunner
        source = inspect.getsource(ReplicatorRunner._generate_multi_section)
        assert "asyncio.to_thread" in source
        # Should not have direct Image.open at module level
        assert "img = Image.open(image_path)" not in source


class TestAnalysisAsyncIO:
    """Verify analysis.py performs its API call without blocking the event loop.

    task_003: the blocking `client.messages.create` wrapped in `asyncio.to_thread`
    was replaced by a native `AsyncAnthropic` streaming call, which is non-blocking
    by construction (no thread pool needed).
    """

    def test_analysis_uses_async_anthropic(self):
        """analysis module should use the native async client (AsyncAnthropic)."""
        import app.services.replicator.analysis as mod
        source = inspect.getsource(mod)
        assert "AsyncAnthropic" in source

    def test_analysis_does_not_use_sync_client_create(self):
        """analysis must not call the blocking sync client.messages.create."""
        import app.services.replicator.analysis as mod
        source = inspect.getsource(mod)
        # The old blocking pattern must be gone.
        assert "image_generator.client.messages.create" not in source
        # It streams instead.
        assert "messages.stream" in source


class TestRefinementAsyncIO:
    """Verify refinement.py uses async I/O."""

    def test_refinement_imports_aiofiles(self):
        """refinement module should import aiofiles."""
        import app.services.replicator.refinement as mod
        source = inspect.getsource(mod)
        assert "import aiofiles" in source

    # task_010: refine_generated_code (full-regeneration path) was removed; the
    # generation loop now uses the strict-tool-use patch loop in the runner.
    # The former asyncio.to_thread image/API tests targeted that function and no
    # longer apply. Brush-up (below) remains and keeps its async I/O.

    def _brushup_flow_source(self) -> str:
        """Combined source of the whole brush-up flow.

        task_011: reads moved into _run_brushup_patch_loop and writes into
        _ratchet_apply_brushup (post_generation_url_refinement now delegates).
        """
        from app.services.replicator import refinement as refinement_mod

        return "\n".join(
            inspect.getsource(fn)
            for fn in (
                refinement_mod.post_generation_url_refinement,
                refinement_mod._run_brushup_patch_loop,
                refinement_mod._ratchet_apply_brushup,
            )
        )

    def test_brushup_flow_uses_aiofiles_for_read(self):
        """The brush-up flow reads the generated files via aiofiles (no blocking
        open() for reads)."""
        source = self._brushup_flow_source()
        assert "aiofiles.open" in source
        for line in source.split("\n"):
            stripped = line.strip()
            # PIL's Image.open(...) is not a bare open(); only flag builtin open().
            if stripped.startswith("with open(") and "'r'" in stripped:
                pytest.fail(f"Found synchronous open() for reading in brush-up flow: {stripped}")

    def test_brushup_flow_uses_aiofiles_for_write(self):
        """The brush-up flow reads AND writes the code files via aiofiles: 3
        reads (_run_brushup_patch_loop) + 3 writes (_ratchet_apply_brushup)."""
        source = self._brushup_flow_source()
        aiofiles_count = source.count("aiofiles.open")
        assert aiofiles_count >= 6, (
            f"Expected at least 6 aiofiles.open calls (3 reads + 3 writes), found {aiofiles_count}"
        )
        for line in source.split("\n"):
            stripped = line.strip()
            if stripped.startswith("with open(") and "'w'" in stripped:
                pytest.fail(f"Found synchronous open() for writing in brush-up flow: {stripped}")


class TestQueriesAsyncIO:
    """Verify queries.py uses async subprocess for select_directory."""

    def test_select_directory_is_async(self):
        """select_directory should be an async method."""
        from app.schema.queries import Query
        assert inspect.iscoroutinefunction(Query.select_directory)

    def test_select_directory_uses_async_subprocess(self):
        """select_directory should use asyncio.create_subprocess_exec, not subprocess.run."""
        from app.schema.queries import Query
        source = inspect.getsource(Query.select_directory)
        assert "asyncio.create_subprocess_exec" in source
        assert "subprocess.run" not in source

    def test_select_directory_has_timeout(self):
        """select_directory should implement timeout via asyncio.wait_for."""
        from app.schema.queries import Query
        source = inspect.getsource(Query.select_directory)
        assert "asyncio.wait_for" in source
        assert "timeout=120" in source

    def test_queries_does_not_import_subprocess(self):
        """queries module should not import the subprocess module anymore."""
        import app.schema.queries as mod
        source = inspect.getsource(mod)
        assert "import subprocess" not in source

    @pytest.mark.asyncio
    async def test_select_directory_non_mac_still_works(self):
        """select_directory should still raise ValueError on non-macOS."""
        from app.schema import schema
        with patch("app.schema.queries.platform") as mock_platform:
            mock_platform.system.return_value = "Linux"
            result = await schema.execute("{ selectDirectory }")
        assert result.errors is not None
        assert "macOS" in str(result.errors[0])


class TestSaveFilesIntegration:
    """Integration tests for _save_files with aiofiles."""

    @pytest.mark.asyncio
    async def test_save_files_writes_all_three_files(self, tmp_output_dir):
        """_save_files should create HTML, CSS, and JS files using aiofiles."""
        from app.services.replicator_runner import ReplicatorRunner

        runner = ReplicatorRunner.__new__(ReplicatorRunner)
        code = {
            "html": "<html><head></head><body>Test</body></html>",
            "css": "body { margin: 0; }",
            "js": "console.log('test');",
        }

        with patch("app.services.replicator_runner.update_replication_files", new_callable=AsyncMock):
            result = await runner._save_files("test-job-id", code, output_dir=tmp_output_dir)

        assert os.path.exists(os.path.join(result, "index.html"))
        assert os.path.exists(os.path.join(result, "styles.css"))
        assert os.path.exists(os.path.join(result, "script.js"))

        with open(os.path.join(result, "index.html"), "r") as f:
            html_content = f.read()
        assert "Test" in html_content

        with open(os.path.join(result, "styles.css"), "r") as f:
            css_content = f.read()
        assert "margin: 0" in css_content

        with open(os.path.join(result, "script.js"), "r") as f:
            js_content = f.read()
        assert "console.log" in js_content
