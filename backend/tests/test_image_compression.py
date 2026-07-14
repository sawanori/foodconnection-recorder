"""Tests for the non-destructive image encoding policy in BaseImageGenerator.

task_004: crop is fully removed, JPEG quality never drops below MIN_JPEG_QUALITY
and scale never drops below MIN_IMAGE_SCALE. When an image cannot fit the base64
budget within those floors, a TileRequiredError is raised and callers fall back to
encode_image_as_tiles() (vertical tiling with overlap, each tile <= MAX_TILE_LONG_EDGE).
"""
import base64
import io

import pytest
from PIL import Image

from app.config import settings
from app.services.replicator.base_image_generator import (
    BaseImageGenerator,
    ImageGenerationError,
    TileRequiredError,
)


class ConcreteGenerator(BaseImageGenerator):
    """Minimal concrete implementation for testing the base class methods."""

    async def generate_from_image(self, image_path, **kwargs):
        return {"html": "", "css": "", "js": ""}

    async def fix_code(self, current_code, diff_report, image_path=None):
        return current_code

    def get_model_name(self):
        return "test"


def _noise_image(width: int, height: int, sigma: float = 90.0) -> Image.Image:
    """A high-entropy RGB image that resists JPEG compression (forces tiling)."""
    return Image.effect_noise((width, height), sigma).convert("RGB")


def _b64_len(b64: str) -> int:
    return len(b64.encode("utf-8"))


def _jpeg_base64_len(img: Image.Image, quality: int) -> int:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return _b64_len(base64.standard_b64encode(buf.getvalue()).decode("utf-8"))


class TestEncodeBasics:
    def setup_method(self):
        self.gen = ConcreteGenerator()

    def test_encode_returns_valid_base64_and_media_type(self):
        img = Image.new("RGB", (100, 100), color="white")
        data, media_type = self.gen._encode_image_to_base64(img)
        assert isinstance(data, str)
        assert media_type in ("image/png", "image/jpeg")
        assert len(base64.b64decode(data)) > 0

    def test_small_image_encodes_as_png(self):
        """A tiny image comfortably fits the budget and stays lossless PNG."""
        img = Image.new("RGB", (10, 10), color="green")
        _, media_type = self.gen._encode_image_to_base64(img)
        assert media_type == "image/png"

    def test_old_lossy_compress_and_encode_removed(self):
        """The old scale-0.25 / q60 degradation path no longer exists."""
        assert not hasattr(self.gen, "_compress_and_encode")


class TestNoCrop:
    """task_004: full-page screenshots must not be cropped anymore."""

    def setup_method(self):
        self.gen = ConcreteGenerator()

    def test_prepare_image_does_not_crop_tall_page(self, tmp_path):
        """A 973x5000 page (h > w*3) must be returned at full height."""
        src = Image.new("RGB", (973, 5000), color="white")
        path = tmp_path / "fullpage.png"
        src.save(path)

        img, returned_path = self.gen._prepare_image(str(path))

        assert img.size == (973, 5000), "image must not be cropped"
        assert returned_path == str(path)

    def test_prepare_image_has_no_skip_crop_parameter(self):
        """The skip_crop knob is fully removed from the signature."""
        import inspect

        params = inspect.signature(self.gen._prepare_image).parameters
        assert "skip_crop" not in params


class TestQualityFloor:
    """quality >= MIN_JPEG_QUALITY and scale >= MIN_IMAGE_SCALE, always."""

    def setup_method(self):
        self.gen = ConcreteGenerator()

    def test_jpeg_output_never_below_quality_floor(self):
        """
        A moderately large photo that needs JPEG but still fits the budget must
        be encoded at a quality >= MIN_JPEG_QUALITY (never the old q60).

        We assert by size: the returned JPEG must not be smaller than what the
        floor quality produces at the smallest permitted scale. If it were
        encoded below the floor it would be strictly smaller.
        """
        img = _noise_image(973, 900, sigma=60.0)
        # Budget chosen so the image needs JPEG but fits within the floor.
        budget = 1_000_000
        data, media_type = self.gen._encode_image_to_base64(
            img, max_base64_size_bytes=budget
        )
        assert media_type == "image/jpeg"
        assert _b64_len(data) <= budget

        # Lower bound: the smallest output the floor allows (min scale, min quality).
        min_scale = settings.MIN_IMAGE_SCALE
        min_q = settings.MIN_JPEG_QUALITY
        floor_img = img.resize(
            (int(img.width * min_scale), int(img.height * min_scale)),
            Image.Resampling.LANCZOS,
        )
        floor_len = _jpeg_base64_len(floor_img, min_q)
        assert _b64_len(data) >= floor_len, (
            "output is smaller than the quality/scale floor allows -> "
            "it must have been degraded below the floor"
        )

    def test_raises_tile_required_when_budget_unreachable_within_floor(self):
        """
        If even (min scale, min quality) exceeds the budget, we must raise
        TileRequiredError instead of degrading further.
        """
        img = _noise_image(973, 900, sigma=90.0)
        # Tiny budget: unreachable at q80 / scale 0.9 for a noisy 973x900 image.
        with pytest.raises(TileRequiredError):
            self.gen._encode_image_to_base64(img, max_base64_size_bytes=150_000)

    def test_tall_noisy_page_triggers_tile_required_at_default_budget(self):
        """A 973x7000 noisy page exceeds the default 3.6MB budget within the floor.

        (At scale 0.9 / q80 this image is ~4.06MB base64, above the 3.6MB budget,
        so no in-floor encoding fits and tiling is required.)
        """
        img = _noise_image(973, 7000, sigma=90.0)
        with pytest.raises(TileRequiredError):
            self.gen._encode_image_to_base64(img)


class TestTiling:
    """encode_image_as_tiles: full coverage, overlap, per-tile long-edge cap."""

    def setup_method(self):
        self.gen = ConcreteGenerator()

    def test_tiles_cover_full_height_with_overlap(self):
        """
        Tiles' y-ranges union to the full height, tiles are ordered top-to-bottom,
        and adjacent tiles overlap by at least TILE_OVERLAP_PX.
        """
        width, height = 973, 6000
        img = Image.new("RGB", (width, height), color="white")
        tiles = self.gen.encode_image_as_tiles(img)

        assert len(tiles) >= 2
        # Ordered and starts at 0 / ends at height.
        assert tiles[0]["y_start"] == 0
        assert tiles[-1]["y_end"] == height
        for t in tiles:
            assert t["y_start"] < t["y_end"]
            assert len(base64.b64decode(t["data"])) > 0
            assert t["media_type"] in ("image/png", "image/jpeg")

        # Union coverage: no gaps between consecutive tiles.
        for i in range(len(tiles) - 1):
            cur, nxt = tiles[i], tiles[i + 1]
            assert nxt["y_start"] <= cur["y_end"], "gap between tiles"
            # Adjacent tiles overlap by at least the overlap band.
            overlap = cur["y_end"] - nxt["y_start"]
            assert overlap >= self.gen.TILE_OVERLAP_PX

        covered = set()
        for t in tiles:
            covered.update(range(t["y_start"], t["y_end"]))
        assert covered == set(range(height))

    def test_each_tile_long_edge_within_limit(self):
        """Every tile's long edge must be <= MAX_TILE_LONG_EDGE (2576)."""
        width, height = 973, 6000
        img = Image.new("RGB", (width, height), color="white")
        tiles = self.gen.encode_image_as_tiles(img)

        for t in tiles:
            tile_height = t["y_end"] - t["y_start"]
            long_edge = max(width, tile_height)
            assert long_edge <= settings.MAX_TILE_LONG_EDGE, (
                f"tile long edge {long_edge} exceeds {settings.MAX_TILE_LONG_EDGE}"
            )

    def test_noisy_page_tiles_are_all_within_budget_and_floor(self):
        """
        For a noisy page that cannot fit as one image, every produced tile must
        itself fit the budget (encoded within the quality floor by re-tiling).
        """
        budget = settings.MAX_IMAGE_BASE64_SIZE
        img = _noise_image(973, 7000, sigma=90.0)
        tiles = self.gen.encode_image_as_tiles(img, max_base64_size_bytes=budget)
        assert len(tiles) >= 2
        for t in tiles:
            assert _b64_len(t["data"]) <= budget

    def test_exceeding_max_tiles_raises(self, monkeypatch):
        """A page too tall to tile within MAX_TILES_PER_REQUEST raises."""
        # ceil(30000 / 2576) = 12 tiles > 8 -> abnormally long page.
        img = Image.new("RGB", (973, 30000), color="white")
        with pytest.raises(ImageGenerationError):
            self.gen.encode_image_as_tiles(img)

    def test_exceeding_max_tiles_respects_config(self, monkeypatch):
        """The cap is driven by MAX_TILES_PER_REQUEST (config-driven)."""
        monkeypatch.setattr(settings, "MAX_TILES_PER_REQUEST", 2)
        # 973x5000 noise needs >2 tiles to fit the budget within the floor.
        img = _noise_image(973, 5000, sigma=90.0)
        with pytest.raises(ImageGenerationError):
            self.gen.encode_image_as_tiles(img, max_base64_size_bytes=300_000)
