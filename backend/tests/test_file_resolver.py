"""Tests for find_png_files common function in file_resolver.py.

Validates PNG file search priority:
1. screenshots/ subdirectory (priority)
2. Folder root (backward compatibility)
3. Recursive search (fallback)
4. Empty list when no PNGs found
"""
import os

from tests.conftest import _create_minimal_png


class TestFindPngFilesInScreenshotsDir:
    """find_png_files should prioritize screenshots/ subdirectory."""

    def test_finds_png_in_screenshots_subdir(self, tmp_output_dir):
        """When screenshots/ contains PNGs, they should be returned."""
        screenshots_dir = os.path.join(tmp_output_dir, "screenshots")
        os.makedirs(screenshots_dir)
        _create_minimal_png(os.path.join(screenshots_dir, "page_001.png"))
        _create_minimal_png(os.path.join(screenshots_dir, "page_002.png"))

        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert len(result) == 2
        for f in result:
            assert f.endswith(".png")
            assert "screenshots" in f

    def test_screenshots_dir_takes_priority_over_root(self, tmp_output_dir):
        """When both screenshots/ and root have PNGs, screenshots/ wins."""
        screenshots_dir = os.path.join(tmp_output_dir, "screenshots")
        os.makedirs(screenshots_dir)
        _create_minimal_png(os.path.join(screenshots_dir, "ss_001.png"))
        _create_minimal_png(os.path.join(tmp_output_dir, "root_001.png"))

        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert len(result) == 1
        assert "screenshots" in result[0]
        assert "root_001" not in result[0]


class TestFindPngFilesInRoot:
    """find_png_files should fall back to root directory."""

    def test_finds_png_in_root_when_no_screenshots_dir(self, tmp_output_dir):
        """When no screenshots/ exists, PNGs in root should be returned."""
        _create_minimal_png(os.path.join(tmp_output_dir, "capture_001.png"))
        _create_minimal_png(os.path.join(tmp_output_dir, "capture_002.png"))

        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert len(result) == 2
        for f in result:
            assert f.endswith(".png")

    def test_finds_png_in_root_when_screenshots_dir_empty(self, tmp_output_dir):
        """When screenshots/ exists but is empty, PNGs in root should be returned."""
        screenshots_dir = os.path.join(tmp_output_dir, "screenshots")
        os.makedirs(screenshots_dir)
        # No PNGs in screenshots/
        _create_minimal_png(os.path.join(tmp_output_dir, "root_capture.png"))

        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert len(result) == 1
        assert "root_capture.png" in result[0]


class TestFindPngFilesRecursive:
    """find_png_files should fall back to recursive search."""

    def test_finds_png_in_subdirectory(self, tmp_output_dir):
        """When PNGs are only in a non-screenshots subdirectory, recursive search finds them."""
        nested_dir = os.path.join(tmp_output_dir, "data", "images")
        os.makedirs(nested_dir)
        _create_minimal_png(os.path.join(nested_dir, "deep_001.png"))

        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert len(result) == 1
        assert "deep_001.png" in result[0]


class TestFindPngFilesEmpty:
    """find_png_files should return empty list when no PNGs exist."""

    def test_returns_empty_list_for_empty_dir(self, tmp_output_dir):
        """An empty directory should return empty list."""
        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert result == []

    def test_returns_empty_list_for_non_png_files(self, tmp_output_dir):
        """Directory with only non-PNG files should return empty list."""
        # Create non-PNG files
        with open(os.path.join(tmp_output_dir, "readme.txt"), "w") as f:
            f.write("test")
        with open(os.path.join(tmp_output_dir, "index.html"), "w") as f:
            f.write("<html></html>")

        from app.services.replicator.file_resolver import find_png_files

        result = find_png_files(tmp_output_dir)

        assert result == []
