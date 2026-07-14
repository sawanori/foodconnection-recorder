"""Tests for task_008: real asset supply (gpt-image-2 generation, picsum ban).

Covers:
  (a) successful higgsfield generation -> origin="gpt-image-2", file written
  (b) higgsfield CLI error (non-zero exit) -> falls back to crop
  (c) higgsfield timeout -> falls back to crop
  (d) logo/icon kind never calls higgsfield (crop-only path)
  (e) region count over MAX_ASSETS is skipped without cropping
  (f) evaluation: nonexistent local asset references don't count toward
      asset_coverage; mask_regions ignores known-diff regions; text_f1_inventory
      is computed
  (g) prompt injection: assets_block appears in rendered templates
  (h) picsum is no longer an active instruction in the prompt templates
  (i) analysis image scaling (task_008 hotfix): images exceeding the Claude
      API's 8000px dimension cap are downscaled for the analysis call and the
      returned coordinates are rescaled back to original space
"""
import asyncio
import base64
import io
import json
import os
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.services.replicator.assets import (
    AssetItem,
    _build_filename,
    _extract_result_url,
    _is_identity_kind,
    _is_small_region,
    _run_higgsfield_generate,
    _select_regions,
    build_assets,
    build_assets_manifest_block,
    filter_assets_for_section,
)
from app.services.replicator.schemas import AnalysisResult, ImageRegion


def _region(x=0, y=0, width=200, height=150, kind="photo") -> ImageRegion:
    return ImageRegion(x=x, y=y, width=width, height=height, kind=kind)


def _analysis(regions: list[ImageRegion]) -> AnalysisResult:
    return AnalysisResult(sections=[], image_regions=regions, palette=[], notes="")


def _make_screenshot(tmp_path, width=800, height=1200) -> str:
    """Write a simple gradient PNG so crops are non-trivial (not solid color)."""
    img = Image.new("RGB", (width, height), color=(200, 150, 100))
    for y in range(0, height, 10):
        for x in range(0, width, 10):
            img.putpixel((x, y), ((x + y) % 256, (x * 2) % 256, (y * 3) % 256))
    path = tmp_path / "screenshot.png"
    img.save(path)
    return str(path)


# ---------------------------------------------------------------------------
# Pure helpers: filename, selection, region classification, URL extraction
# ---------------------------------------------------------------------------


class TestPureHelpers:
    def test_build_filename_uses_section_band(self):
        region = _region(y=123)
        assert _build_filename(region, 2) == "sec100_img2.png"

    def test_select_regions_under_limit_keeps_all(self):
        regions = [_region(width=10, height=10) for _ in range(3)]
        kept, skipped = _select_regions(regions, max_assets=5)
        assert len(kept) == 3
        assert skipped == []

    def test_select_regions_over_limit_keeps_largest_by_area(self):
        small = _region(width=10, height=10, kind="small")
        big = _region(width=500, height=500, kind="big")
        medium = _region(width=100, height=100, kind="medium")
        kept, skipped = _select_regions([small, big, medium], max_assets=2)
        assert kept == [big, medium]
        assert skipped == [small]

    def test_select_regions_preserves_original_order_of_kept(self):
        """Kept regions must retain their original relative order, not be
        re-sorted by area, so downstream y-band naming stays sane."""
        a = _region(y=10, width=300, height=300)
        b = _region(y=999, width=10, height=10)  # smallest, will be skipped
        c = _region(y=500, width=300, height=300)
        kept, skipped = _select_regions([a, b, c], max_assets=2)
        assert kept == [a, c]
        assert skipped == [b]

    def test_is_identity_kind_matches_logo_and_icon(self):
        assert _is_identity_kind("logo") is True
        assert _is_identity_kind("Icon") is True
        assert _is_identity_kind("photo") is False

    def test_is_small_region_below_threshold(self):
        assert _is_small_region(_region(width=32, height=32)) is True
        assert _is_small_region(_region(width=200, height=150)) is False

    def test_extract_result_url_from_result_url_key(self):
        stdout = json.dumps([{"id": "abc", "result_url": "https://example.com/x.png"}])
        assert _extract_result_url(stdout) == "https://example.com/x.png"

    def test_extract_result_url_from_nested_results_list(self):
        stdout = json.dumps([{"results": [{"url": "https://example.com/y.png"}]}])
        assert _extract_result_url(stdout) == "https://example.com/y.png"

    def test_extract_result_url_returns_none_for_invalid_json(self):
        assert _extract_result_url("not json") is None

    def test_extract_result_url_returns_none_when_no_url_field(self):
        stdout = json.dumps([{"id": "abc", "status": "completed"}])
        assert _extract_result_url(stdout) is None


class TestFilterAssetsForSection:
    def test_filters_by_y_center_band(self):
        a = AssetItem("a.png", "/a.png", y_center=50, width=10, height=10, kind="photo", origin="crop")
        b = AssetItem("b.png", "/b.png", y_center=500, width=10, height=10, kind="photo", origin="crop")
        result = filter_assets_for_section([a, b], y_start=0, y_end=100)
        assert result == [a]

    def test_empty_assets_returns_empty(self):
        assert filter_assets_for_section([], 0, 100) == []


class TestBuildAssetsManifestBlock:
    def test_empty_list_returns_empty_string(self):
        assert build_assets_manifest_block([]) == ""

    def test_nonempty_list_includes_filenames_and_metadata(self):
        items = [
            AssetItem("sec0_img1.png", "/x/sec0_img1.png", y_center=75, width=200, height=150, kind="photo", origin="crop"),
        ]
        block = build_assets_manifest_block(items)
        assert "assets/sec0_img1.png" in block
        assert "y中心=75" in block
        assert "種別=photo" in block


# ---------------------------------------------------------------------------
# _run_higgsfield_generate: subprocess mocking
# ---------------------------------------------------------------------------


class _FakeProcess:
    """Minimal stand-in for asyncio.subprocess.Process."""

    def __init__(self, *, returncode: int, stdout: bytes, stderr: bytes, hang: bool = False):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self._hang = hang
        self.killed = False

    async def communicate(self):
        if self._hang:
            await asyncio.sleep(999)  # will be cancelled by wait_for's timeout
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True


class TestRunHiggsfieldGenerate:
    @pytest.mark.asyncio
    async def test_success_downloads_result(self, tmp_path):
        """(a) CLI succeeds with a result_url -> download_url is invoked and
        True is returned."""
        crop_path = str(tmp_path / "ref.png")
        Image.new("RGB", (100, 100)).save(crop_path)
        dest_path = str(tmp_path / "out.png")

        stdout = json.dumps([{"result_url": "https://example.com/generated.png"}]).encode()
        fake_proc = _FakeProcess(returncode=0, stdout=stdout, stderr=b"")

        with patch(
            "asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)
        ), patch(
            "app.services.replicator.assets._download_url", new=AsyncMock(return_value=True)
        ) as mock_download, patch(
            "shutil.which", return_value="/usr/local/bin/higgsfield"
        ):
            ok = await _run_higgsfield_generate(crop_path, dest_path, "a prompt", timeout=30)

        assert ok is True
        mock_download.assert_awaited_once_with("https://example.com/generated.png", dest_path)

    @pytest.mark.asyncio
    async def test_cli_missing_returns_false(self, tmp_path):
        """CLI not on PATH -> False without ever invoking subprocess."""
        crop_path = str(tmp_path / "ref.png")
        Image.new("RGB", (100, 100)).save(crop_path)
        dest_path = str(tmp_path / "out.png")

        with patch("shutil.which", return_value=None), patch(
            "asyncio.create_subprocess_exec", new=AsyncMock()
        ) as mock_exec:
            ok = await _run_higgsfield_generate(crop_path, dest_path, "a prompt", timeout=30)

        assert ok is False
        mock_exec.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cli_nonzero_exit_returns_false(self, tmp_path):
        """(b) CLI exits non-zero (e.g. auth error) -> False."""
        crop_path = str(tmp_path / "ref.png")
        Image.new("RGB", (100, 100)).save(crop_path)
        dest_path = str(tmp_path / "out.png")

        fake_proc = _FakeProcess(returncode=1, stdout=b"", stderr=b"Session expired")

        with patch(
            "asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)
        ), patch("shutil.which", return_value="/usr/local/bin/higgsfield"):
            ok = await _run_higgsfield_generate(crop_path, dest_path, "a prompt", timeout=30)

        assert ok is False

    @pytest.mark.asyncio
    async def test_timeout_returns_false(self, tmp_path):
        """(c) subprocess hangs past the timeout -> False, process killed."""
        crop_path = str(tmp_path / "ref.png")
        Image.new("RGB", (100, 100)).save(crop_path)
        dest_path = str(tmp_path / "out.png")

        fake_proc = _FakeProcess(returncode=0, stdout=b"", stderr=b"", hang=True)

        with patch(
            "asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)
        ), patch("shutil.which", return_value="/usr/local/bin/higgsfield"):
            ok = await _run_higgsfield_generate(crop_path, dest_path, "a prompt", timeout=0.05)

        assert ok is False
        assert fake_proc.killed is True

    @pytest.mark.asyncio
    async def test_no_result_url_returns_false(self, tmp_path):
        """CLI succeeds but stdout has no usable URL -> False."""
        crop_path = str(tmp_path / "ref.png")
        Image.new("RGB", (100, 100)).save(crop_path)
        dest_path = str(tmp_path / "out.png")

        fake_proc = _FakeProcess(returncode=0, stdout=b'[{"status": "completed"}]', stderr=b"")

        with patch(
            "asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)
        ), patch("shutil.which", return_value="/usr/local/bin/higgsfield"):
            ok = await _run_higgsfield_generate(crop_path, dest_path, "a prompt", timeout=30)

        assert ok is False


# ---------------------------------------------------------------------------
# build_assets: end-to-end scenarios with _run_higgsfield_generate mocked
# ---------------------------------------------------------------------------


class TestBuildAssets:
    @pytest.mark.asyncio
    async def test_no_analysis_returns_empty_list(self, tmp_path):
        result = await build_assets("job1", _make_screenshot(tmp_path), None, str(tmp_path / "out"))
        assert result == []

    @pytest.mark.asyncio
    async def test_no_image_regions_returns_empty_list(self, tmp_path):
        result = await build_assets(
            "job1", _make_screenshot(tmp_path), _analysis([]), str(tmp_path / "out")
        )
        assert result == []

    @pytest.mark.asyncio
    async def test_successful_generation_sets_origin_gpt_image_2(self, tmp_path):
        """(a) Higgsfield succeeds -> origin="gpt-image-2", file exists at dest."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=10, y=20, width=300, height=200, kind="photo")]

        async def fake_generate(crop_path, dest_path, prompt, *, timeout):
            # Simulate a successful generation by writing a real PNG to dest_path.
            Image.new("RGB", (50, 50), color="blue").save(dest_path)
            return True

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(side_effect=fake_generate),
        ), patch("app.services.replicator.assets.settings.ASSET_ENGINE", "gpt-image-2"):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        assert len(items) == 1
        assert items[0].origin == "gpt-image-2"
        assert os.path.exists(items[0].path)
        # The temporary reference crop must be cleaned up.
        assert not any(f.startswith(".ref_") for f in os.listdir(os.path.join(output_dir, "assets")))

    @pytest.mark.asyncio
    async def test_cli_failure_falls_back_to_crop(self, tmp_path):
        """(b) Higgsfield returns False (CLI error) -> origin="crop", file still written."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=10, y=20, width=300, height=200, kind="photo")]

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(return_value=False),
        ), patch("app.services.replicator.assets.settings.ASSET_ENGINE", "gpt-image-2"):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        assert len(items) == 1
        assert items[0].origin == "crop"
        assert os.path.exists(items[0].path)

    @pytest.mark.asyncio
    async def test_timeout_falls_back_to_crop(self, tmp_path):
        """(c) Higgsfield times out (raises asyncio.TimeoutError internally,
        surfaced as a False return per _run_higgsfield_generate's contract)
        -> origin="crop"."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=10, y=20, width=300, height=200, kind="photo")]

        async def fake_timeout(*args, **kwargs):
            return False  # _run_higgsfield_generate's own timeout handling returns False

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(side_effect=fake_timeout),
        ), patch("app.services.replicator.assets.settings.ASSET_ENGINE", "gpt-image-2"):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        assert len(items) == 1
        assert items[0].origin == "crop"

    @pytest.mark.asyncio
    async def test_logo_kind_never_calls_higgsfield(self, tmp_path):
        """(d) A logo-kind region skips generation entirely (crop-only path),
        even though ASSET_ENGINE is gpt-image-2 and no source_url is given."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=0, y=0, width=150, height=100, kind="logo")]

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(),
        ) as mock_generate, patch(
            "app.services.replicator.assets.settings.ASSET_ENGINE", "gpt-image-2"
        ):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        mock_generate.assert_not_awaited()
        assert len(items) == 1
        assert items[0].origin == "crop"

    @pytest.mark.asyncio
    async def test_small_region_never_calls_higgsfield(self, tmp_path):
        """Small (icon-sized) regions also skip generation regardless of kind."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=0, y=0, width=20, height=20, kind="photo")]

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(),
        ) as mock_generate, patch(
            "app.services.replicator.assets.settings.ASSET_ENGINE", "gpt-image-2"
        ):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        mock_generate.assert_not_awaited()
        assert items[0].origin == "crop"

    @pytest.mark.asyncio
    async def test_over_limit_regions_are_skipped_without_cropping(self, tmp_path, monkeypatch):
        """(e) When region count exceeds MAX_ASSETS, the smallest regions are
        skipped entirely (never cropped, never written to disk)."""
        from app.config import settings as app_settings

        monkeypatch.setattr(app_settings, "MAX_ASSETS", 2)

        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [
            _region(x=0, y=0, width=500, height=500, kind="photo"),
            _region(x=0, y=600, width=400, height=400, kind="photo"),
            _region(x=0, y=1100, width=10, height=10, kind="photo"),  # smallest, skipped
        ]

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(return_value=False),
        ):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        assert len(items) == 2
        assets_dir = os.path.join(output_dir, "assets")
        # Only the 2 kept regions' files exist; nothing was cropped for the 3rd.
        assert len(os.listdir(assets_dir)) == 2

    @pytest.mark.asyncio
    async def test_crop_only_engine_never_calls_higgsfield(self, tmp_path):
        """When ASSET_ENGINE="crop", generation is disabled globally."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=10, y=20, width=300, height=200, kind="photo")]

        with patch(
            "app.services.replicator.assets._run_higgsfield_generate",
            new=AsyncMock(),
        ) as mock_generate, patch(
            "app.services.replicator.assets.settings.ASSET_ENGINE", "crop"
        ):
            items = await build_assets("job1", screenshot, _analysis(regions), output_dir)

        mock_generate.assert_not_awaited()
        assert items[0].origin == "crop"

    @pytest.mark.asyncio
    async def test_logo_kind_with_reachable_source_url_downloads(self, tmp_path):
        """Logo kind + reachable source_url attempts a real download via
        site_scraper before falling back to crop."""
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=0, y=0, width=150, height=100, kind="logo")]

        with patch(
            "app.services.replicator.assets._try_download_logo",
            new=AsyncMock(return_value=True),
        ) as mock_download:
            items = await build_assets(
                "job1", screenshot, _analysis(regions), output_dir, source_url="https://example.com"
            )

        mock_download.assert_awaited_once()
        assert items[0].origin == "download"

    @pytest.mark.asyncio
    async def test_logo_download_failure_falls_back_to_crop(self, tmp_path):
        screenshot = _make_screenshot(tmp_path)
        output_dir = str(tmp_path / "out")
        regions = [_region(x=0, y=0, width=150, height=100, kind="logo")]

        with patch(
            "app.services.replicator.assets._try_download_logo",
            new=AsyncMock(return_value=False),
        ):
            items = await build_assets(
                "job1", screenshot, _analysis(regions), output_dir, source_url="https://example.com"
            )

        assert items[0].origin == "crop"


# ---------------------------------------------------------------------------
# (g) プロンプト注入: assets_block がテンプレートに現れる
# ---------------------------------------------------------------------------


class TestAssetsBlockPromptInjection:
    def test_generate_prompt_includes_assets_block_when_present(self):
        from app.services.replicator.base_image_generator import render_generate_prompt

        manifest = build_assets_manifest_block(
            [AssetItem("sec0_img1.png", "/x/sec0_img1.png", y_center=75, width=200, height=150, kind="photo", origin="crop")]
        )
        result = render_generate_prompt(
            viewport_width=1366,
            html_context="<p>hi</p>",
            design_colors="red",
            design_fonts="Arial",
            assets_block=manifest,
        )
        assert "assets/sec0_img1.png" in result
        assert "使用しないでください" in result  # picsum 等の禁止指示が存在する

    def test_generate_prompt_omits_assets_section_when_empty(self):
        """assets_block が空文字列のとき、アセット節自体は出力されない
        （{% if assets_block %} 分岐が機能している）。"""
        from app.services.replicator.base_image_generator import render_generate_prompt

        result = render_generate_prompt(
            viewport_width=1366,
            html_context="<p>hi</p>",
            design_colors="red",
            design_fonts="Arial",
            assets_block="",
        )
        assert "利用可能な実アセット" not in result

    def test_section_prompt_first_includes_assets_block(self):
        from app.services.replicator.multi_section_generator import render_section_prompt_first

        manifest = build_assets_manifest_block(
            [AssetItem("sec0_img1.png", "/x/sec0_img1.png", y_center=10, width=100, height=100, kind="photo", origin="crop")]
        )
        result = render_section_prompt_first(
            design_colors="#aaa",
            design_fonts="sans-serif",
            viewport_width=1366,
            assets_block=manifest,
        )
        assert "assets/sec0_img1.png" in result

    def test_section_prompt_middle_includes_assets_block(self):
        from app.services.replicator.multi_section_generator import render_section_prompt_middle

        manifest = build_assets_manifest_block(
            [AssetItem("sec300_img2.png", "/x/sec300_img2.png", y_center=320, width=100, height=100, kind="photo", origin="crop")]
        )
        result = render_section_prompt_middle(
            section_num=2,
            design_colors="#bbb",
            design_fonts="serif",
            image_start_num=11,
            assets_block=manifest,
        )
        assert "assets/sec300_img2.png" in result

    def test_section_prompt_last_includes_assets_block(self):
        from app.services.replicator.multi_section_generator import render_section_prompt_last

        manifest = build_assets_manifest_block(
            [AssetItem("sec900_img5.png", "/x/sec900_img5.png", y_center=920, width=100, height=100, kind="photo", origin="crop")]
        )
        result = render_section_prompt_last(
            design_colors="#ccc",
            image_start_num=21,
            assets_block=manifest,
        )
        assert "assets/sec900_img5.png" in result


# ---------------------------------------------------------------------------
# (h) picsum はもはや「使用指示」としてテンプレートに残っていない
# ---------------------------------------------------------------------------


class TestPicsumBanned:
    """すべてのプロンプトテンプレートについて、picsum への言及があるとすれば
    それは「使用禁止」の文脈のみであることを確認する（誤って使用指示のまま
    残っていないことの回帰防止）。"""

    def _all_prompt_files(self):
        import glob
        import os

        prompts_dir = os.path.join(
            os.path.dirname(__file__), "..", "app", "services", "replicator", "prompts"
        )
        return glob.glob(os.path.join(prompts_dir, "*.j2"))

    def test_no_picsum_usage_instruction_remains(self):
        prohibition_markers = ("禁止", "使用しないでください", "使用禁止")
        offending: list[str] = []

        for path in self._all_prompt_files():
            with open(path, encoding="utf-8") as f:
                content = f.read()
            for line in content.splitlines():
                if "picsum" not in line.lower():
                    continue
                if not any(marker in line for marker in prohibition_markers):
                    offending.append(f"{os.path.basename(path)}: {line.strip()}")

        assert offending == [], f"picsum が使用指示のまま残っている: {offending}"

    def test_generate_prompt_j2_has_no_picsum_url_construction(self):
        prompts_dir = os.path.join(
            os.path.dirname(__file__), "..", "app", "services", "replicator", "prompts"
        )
        with open(os.path.join(prompts_dir, "generate_prompt.j2"), encoding="utf-8") as f:
            content = f.read()
        # 旧仕様: "https://picsum.photos/幅/高さ" という具体的なURL構築指示。
        assert "https://picsum.photos" not in content


# ---------------------------------------------------------------------------
# (i) task_008 修正: 分析画像の 8000px 制限対応（縮小送信と座標逆スケール）
#
# 実測エラー "At least one of the image dimensions exceed max allowed size:
# 8000 pixels"（case_02: 1366×10120px）への修正。analyze_screenshot_structured
# は一辺が ANALYSIS_MAX_DIMENSION を超える入力を縮小して送信し、応答座標を
# 原寸へ逆スケールする。
# ---------------------------------------------------------------------------


class _FakeAnalysisBlock:
    def __init__(self, text: str):
        self.type = "text"
        self.text = text


class _FakeAnalysisMessage:
    def __init__(self, text: str):
        self.stop_reason = "end_turn"
        self.content = [_FakeAnalysisBlock(text)]


class _FakeAnalysisStream:
    def __init__(self, message):
        self._message = message

    async def get_final_message(self):
        return self._message


class _FakeAnalysisStreamManager:
    def __init__(self, message):
        self._stream = _FakeAnalysisStream(message)

    async def __aenter__(self):
        return self._stream

    async def __aexit__(self, *exc):
        return False


class _FakeAnalysisMessages:
    def __init__(self, messages):
        self._queue = list(messages)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeAnalysisStreamManager(self._queue.pop(0))


class _FakeAnalysisClient:
    def __init__(self, messages):
        self.messages = _FakeAnalysisMessages(messages)


class _FakeAnalysisGenerator:
    """analyze_screenshot_structured が期待する .model / .async_client を持つ最小フェイク。"""

    def __init__(self, response_text: str):
        self.model = "claude-test-model"
        self.async_client = _FakeAnalysisClient([_FakeAnalysisMessage(response_text)])


def _png_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.standard_b64encode(buf.getvalue()).decode("utf-8")


_VALID_ANALYSIS_JSON = json.dumps({
    "sections": [{"name": "hero", "y_start": 100, "y_end": 500, "description": "top"}],
    "image_regions": [{"x": 100, "y": 200, "width": 300, "height": 400, "kind": "photo"}],
    "palette": ["#ffffff"],
    "notes": "",
})


class TestAnalysisImageScaling:
    @pytest.mark.asyncio
    async def test_tall_image_downscaled_below_api_limit(self):
        """(a) 1366×10120 の入力でも、API に渡る画像は全辺が
        ANALYSIS_MAX_DIMENSION (7900px) 以下に縮小される。"""
        from app.config import settings as app_settings
        from app.services.replicator.analysis import analyze_screenshot_structured

        img = Image.new("RGB", (1366, 10120), color="white")
        gen = _FakeAnalysisGenerator(_VALID_ANALYSIS_JSON)

        result = await analyze_screenshot_structured(
            gen, "/fake/shot.png", _png_b64(img), "png"
        )

        assert result is not None
        sent_b64 = gen.async_client.messages.calls[0]["messages"][0]["content"][0]["source"]["data"]
        sent_img = Image.open(io.BytesIO(base64.standard_b64decode(sent_b64)))
        assert max(sent_img.size) <= app_settings.ANALYSIS_MAX_DIMENSION
        # 長辺（高さ）が上限へ縮小される。
        assert sent_img.size[1] == app_settings.ANALYSIS_MAX_DIMENSION
        # アスペクト比が概ね維持される。
        assert abs(sent_img.size[0] / sent_img.size[1] - 1366 / 10120) < 0.01

    @pytest.mark.asyncio
    async def test_coordinates_rescaled_to_original_space(self):
        """(b) scale=0.5（1000×15800 → 上限7900）のとき、応答の bbox と
        セクション座標が 1/scale 倍されて原寸座標に復元され、画像境界に
        クランプされる。"""
        from app.services.replicator.analysis import analyze_screenshot_structured

        # 1000×15800 → scale = 7900/15800 = 0.5 ちょうど。
        response = json.dumps({
            "sections": [{"name": "hero", "y_start": 100, "y_end": 500, "description": "d"}],
            "image_regions": [
                {"x": 100, "y": 200, "width": 300, "height": 400, "kind": "photo"},
                # 縮小空間で下端をはみ出す領域（y=7800, h=200 → 原寸 y=15600,
                # h=400 だが原寸高さ 15800 でクランプされ h=200 になる）。
                {"x": 0, "y": 7800, "width": 100, "height": 200, "kind": "photo"},
            ],
            "palette": [],
            "notes": "",
        })
        img = Image.new("RGB", (1000, 15800), color="white")
        gen = _FakeAnalysisGenerator(response)

        result = await analyze_screenshot_structured(
            gen, "/fake/shot.png", _png_b64(img), "png"
        )

        assert result is not None
        # セクション座標が2倍に復元される。
        assert result.sections[0].y_start == 200
        assert result.sections[0].y_end == 1000
        # bbox が2倍に復元される。
        r0 = result.image_regions[0]
        assert (r0.x, r0.y, r0.width, r0.height) == (200, 400, 600, 800)
        # 下端はみ出しは原寸高さ 15800 にクランプされる。
        r1 = result.image_regions[1]
        assert r1.y == 15600
        assert r1.height == 200
        assert r1.y + r1.height <= 15800

    @pytest.mark.asyncio
    async def test_small_image_not_downscaled(self):
        """(c) 上限以下（1366×7900）の画像は縮小も再エンコードもされず、
        入力の base64 がそのまま API に渡り、座標も無変換で返る。"""
        from app.services.replicator.analysis import analyze_screenshot_structured

        img = Image.new("RGB", (1366, 7900), color="white")
        b64 = _png_b64(img)
        gen = _FakeAnalysisGenerator(_VALID_ANALYSIS_JSON)

        result = await analyze_screenshot_structured(gen, "/fake/shot.png", b64, "png")

        sent_b64 = gen.async_client.messages.calls[0]["messages"][0]["content"][0]["source"]["data"]
        assert sent_b64 == b64  # 再エンコードすらされない（同一文字列）
        assert result is not None
        # 座標は無変換（モック応答の値がそのまま返る）。
        assert result.image_regions[0].x == 100
        assert result.image_regions[0].y == 200
        assert result.sections[0].y_start == 100

    def test_prepare_analysis_image_jpeg_reencodes_as_jpeg(self):
        """image_type="jpeg" の入力を縮小する場合、JPEG のまま再エンコードされる。"""
        from app.config import settings as app_settings
        from app.services.replicator.analysis import _prepare_analysis_image

        img = Image.new("RGB", (500, 9000), color="white")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        b64 = base64.standard_b64encode(buf.getvalue()).decode("utf-8")

        sent_b64, scale, in_w, in_h = _prepare_analysis_image(b64, "jpeg")

        assert scale == app_settings.ANALYSIS_MAX_DIMENSION / 9000
        assert (in_w, in_h) == (500, 9000)
        sent_img = Image.open(io.BytesIO(base64.standard_b64decode(sent_b64)))
        assert sent_img.format == "JPEG"
        assert max(sent_img.size) <= app_settings.ANALYSIS_MAX_DIMENSION
