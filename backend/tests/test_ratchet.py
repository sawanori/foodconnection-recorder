"""Tests for the closed-loop verification flow (task_010).

Verifies that ReplicatorRunner's verification loop:
  1. Uses a ratchet: a patch candidate is adopted only when CFS is
     non-decreasing AND every section score is non-decreasing (_ratchet_ok).
  2. Extracts per-section fragments (html/css/js) from assembled code by the
     `.sec-N` namespace (fragment helpers).
  3. End-to-end via _execute (all boundaries mocked except the in-memory DB):
     (a) passes on iteration 1 -> COMPLETED, having traversed VERIFYING_1;
     (b) a regressive patch is discarded and `best` is kept across all
         MAX_VERIFY_ITERATIONS rounds -> COMPLETED_WITH_WARNINGS;
     (c) an improving patch is adopted and `best` is updated;
     (d) metrics_json records verify_N history plus usage/estimated_cost_usd;
     (e) zero applicable patches -> loop stops immediately.
  4. Brush-up (post_generation_url_refinement) still applies its own ratchet.
  5. Asset parity (case_05 smoke fix): candidate/render temp dirs are
     materialized WITH the job's assets/ (materialize_code_dir) so candidates
     are not systematically under-scored versus `best` (which is evaluated in
     the real output_dir where assets resolve).
"""
import json
import os
import shutil
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, ReplicationJobModel, ReplicationStatus
from app.services.replicator.evaluation import EvalResult
from app.services.replicator_runner import (
    ReplicatorRunner,
    _extract_section_css,
    _extract_section_fragment,
    _extract_section_html,
    _extract_section_js,
    _ratchet_ok,
    materialize_code_dir,
)


def _make_eval(cfs: float, sections: list) -> EvalResult:
    """Build a minimal EvalResult for ratchet comparisons."""
    return EvalResult(
        cfs=cfs,
        visual_overall=cfs,
        visual_sections=sections,
        text_f1=None,
        asset_coverage=100.0,
        height_ratio=1.0,
        details={},
    )


def _make_runner() -> ReplicatorRunner:
    """Build a ReplicatorRunner without invoking __init__ (which needs an API key)."""
    return ReplicatorRunner.__new__(ReplicatorRunner)


# ---------------------------------------------------------------------------
# _ratchet_ok unit-level adoption logic (tolerance-band, case_05 fix)
#   defaults: RATCHET_CFS_ADOPT_MARGIN=0.5, RATCHET_SECTION_TOLERANCE=2.0
#   signature: _ratchet_ok(best, after, initial)
# ---------------------------------------------------------------------------


class TestRatchetOk:
    def test_clear_improvement_is_adopted(self):
        initial = best = _make_eval(70.0, [70.0, 70.0, 70.0])
        after = _make_eval(80.0, [80.0, 82.0, 75.0])
        assert _ratchet_ok(best, after, initial) is True

    def test_a_net_gain_with_tiny_section_dip_within_tolerance_is_adopted(self):
        """(a) The exact case_05 failure: CFS nets +1.5, the max section drop is
        1.0 (< 2.0 tolerance) -> ADOPTED (the old zero-tolerance ratchet rejected
        this, causing the loop to spin without ever improving)."""
        initial = best = _make_eval(65.85, [80.0, 80.0, 80.0, 80.0])
        after = _make_eval(67.35, [80.0, 79.0, 80.0, 80.5])  # +1.5 cfs, worst dip -1.0
        assert _ratchet_ok(best, after, initial) is True

    def test_b_section_drops_more_than_tolerance_from_initial_is_rejected(self):
        """(b) A section 3pt (> tolerance) below the INITIAL floor -> REJECTED
        (anti-mole-whacking guarantee)."""
        initial = _make_eval(70.0, [70.0, 70.0, 70.0])
        best = _make_eval(70.0, [70.0, 70.0, 70.0])
        after = _make_eval(75.0, [80.0, 67.0, 80.0])  # section 1: 70 -> 67 (-3 > tol)
        assert _ratchet_ok(best, after, initial) is False

    def test_c_cfs_gain_below_margin_is_rejected(self):
        """(c) CFS gain of only 0.2 (< 0.5 margin) is measurement noise, not a
        real improvement -> REJECTED."""
        initial = best = _make_eval(70.0, [70.0, 70.0])
        after = _make_eval(70.2, [71.0, 71.0])
        assert _ratchet_ok(best, after, initial) is False

    def test_d_absolute_floor_prevents_cumulative_drift(self):
        """(d) A candidate whose CFS nets a gain vs best but whose section has
        drifted (across earlier adopted steps) 2.5pt below INITIAL is rejected,
        even though it is only 0.5 below the current `best`."""
        initial = _make_eval(60.0, [70.0, 70.0])
        # best already drifted section 0 down to 68.0 (within tolerance of initial).
        best = _make_eval(64.0, [68.0, 70.0])
        # candidate: +1.0 cfs vs best, but section 0 -> 67.4 = 2.6 below initial (>2.0).
        after = _make_eval(65.0, [67.4, 70.0])
        assert _ratchet_ok(best, after, initial) is False

    def test_d_within_floor_across_drift_is_adopted(self):
        """(d cont.) Same drift but the section stays within 2.0 of initial and
        CFS nets a meaningful gain -> adopted."""
        initial = _make_eval(60.0, [70.0, 70.0])
        best = _make_eval(64.0, [68.5, 70.0])
        after = _make_eval(65.0, [68.2, 70.5])  # section 0 = 68.2 (1.8 below initial, ok)
        assert _ratchet_ok(best, after, initial) is True

    def test_mismatched_section_count_is_rejected(self):
        initial = best = _make_eval(70.0, [70.0, 70.0])
        after = _make_eval(90.0, [90.0, 90.0, 90.0])
        assert _ratchet_ok(best, after, initial) is False


# ---------------------------------------------------------------------------
# Per-section fragment extraction from assembled code
# ---------------------------------------------------------------------------


class TestFragmentExtraction:
    ASSEMBLED_HTML = (
        "<!DOCTYPE html>\n<html><head></head><body>\n"
        '<section class="sec-0"><h1>Top</h1></section>\n'
        '<section class="sec-1"><p>Mid <section class="inner">nested</section></p></section>\n'
        '<section class="sec-2"><footer>Bottom</footer></section>\n'
        '<script src="script.js"></script>\n</body></html>\n'
    )
    ASSEMBLED_CSS = (
        ":root {\n  --color-1: #fff;\n}\n\n"
        ".sec-0 h1 { color: red; }\n\n"
        ".sec-1 p { color: green; }\n\n"
        ".sec-2 footer { color: blue; }"
    )
    ASSEMBLED_JS = (
        "(function() { /* sec-0 */\nconsole.log('a');\n})();\n\n"
        "(function() { /* sec-1 */\nconsole.log('b');\n})();"
    )

    def test_extract_html_block_with_nested_section(self):
        frag = _extract_section_html(self.ASSEMBLED_HTML, 1)
        assert frag.startswith('<section class="sec-1">')
        assert frag.endswith("</section>")
        assert "nested" in frag
        # Must not bleed into sec-2.
        assert "Bottom" not in frag

    def test_extract_html_first_and_last(self):
        assert "Top" in _extract_section_html(self.ASSEMBLED_HTML, 0)
        assert "Bottom" in _extract_section_html(self.ASSEMBLED_HTML, 2)

    def test_extract_css_keeps_root_and_matching_rules(self):
        frag = _extract_section_css(self.ASSEMBLED_CSS, 1)
        assert ":root" in frag
        assert ".sec-1 p" in frag
        # Other sections excluded.
        assert ".sec-0" not in frag
        assert ".sec-2" not in frag

    def test_extract_js_iife(self):
        frag = _extract_section_js(self.ASSEMBLED_JS, 1)
        assert "/* sec-1 */" in frag
        assert "console.log('b')" in frag
        assert "console.log('a')" not in frag

    def test_extract_missing_section_returns_empty(self):
        assert _extract_section_html(self.ASSEMBLED_HTML, 9) == ""
        assert _extract_section_css(self.ASSEMBLED_CSS, 9) == ":root {\n  --color-1: #fff;\n}"
        assert _extract_section_js(self.ASSEMBLED_JS, 9) == ""

    def test_extract_fragment_bundles_all_three(self):
        frag = _extract_section_fragment(
            {"html": self.ASSEMBLED_HTML, "css": self.ASSEMBLED_CSS, "js": self.ASSEMBLED_JS},
            0,
        )
        assert "Top" in frag["html"]
        assert ".sec-0 h1" in frag["css"]
        assert "console.log('a')" in frag["js"]


# ---------------------------------------------------------------------------
# _safe_evaluate: exception handling
# ---------------------------------------------------------------------------


class TestSafeEvaluate:
    @pytest.mark.asyncio
    async def test_safe_evaluate_returns_none_on_exception(self):
        runner = _make_runner()
        with patch(
            "app.services.replicator_runner.evaluate",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        ):
            result = await runner._safe_evaluate(
                "/fake/dir", "/fake/target.png", None, stage="initial"
            )
        assert result is None

    @pytest.mark.asyncio
    async def test_safe_evaluate_returns_result_on_success(self):
        runner = _make_runner()
        eval_result = _make_eval(90.0, [90.0])
        with patch(
            "app.services.replicator_runner.evaluate",
            new=AsyncMock(return_value=eval_result),
        ):
            result = await runner._safe_evaluate(
                "/fake/dir", "/fake/target.png", None, stage="initial"
            )
        assert result is eval_result


# ---------------------------------------------------------------------------
# materialize_code_dir: asset parity for temp-dir evaluation (case_05 fix)
# ---------------------------------------------------------------------------


def _write_output_dir_with_assets(tmp_path, html: str):
    """Create an output dir containing index/styles/script + assets/img1.png."""
    output_dir = tmp_path / "output"
    (output_dir / "assets").mkdir(parents=True)
    _make_small_png(str(output_dir / "assets" / "img1.png"))
    (output_dir / "index.html").write_text(html, encoding="utf-8")
    (output_dir / "styles.css").write_text("", encoding="utf-8")
    (output_dir / "script.js").write_text("", encoding="utf-8")
    return output_dir


class TestMaterializeCodeDir:
    CODE = {
        "html": '<html><body><img src="assets/img1.png"></body></html>',
        "css": "body { margin: 0; }",
        "js": "console.log('x');",
    }

    def test_materializes_files_and_assets_and_survives_cleanup(self, tmp_path):
        """(a) assets from source_dir resolve inside the temp dir; removing the
        temp dir does NOT delete the original assets (symlink safety)."""
        output_dir = _write_output_dir_with_assets(tmp_path, self.CODE["html"])

        temp_dir = materialize_code_dir(self.CODE, "mat_test_", str(output_dir))
        try:
            assert os.path.isfile(os.path.join(temp_dir, "index.html"))
            assert os.path.isfile(os.path.join(temp_dir, "styles.css"))
            assert os.path.isfile(os.path.join(temp_dir, "script.js"))
            # The asset resolves through the symlink (or copy) in the temp dir.
            assert os.path.isfile(os.path.join(temp_dir, "assets", "img1.png"))
            with open(os.path.join(temp_dir, "index.html"), encoding="utf-8") as f:
                assert 'img src="assets/img1.png"' in f.read()
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

        # Cleanup removed the temp dir but the ORIGINAL assets are untouched.
        assert not os.path.exists(temp_dir)
        assert (output_dir / "assets" / "img1.png").is_file()

    def test_no_source_dir_works(self, tmp_path):
        """(c) source_dir=None keeps the previous behavior (no assets entry)."""
        temp_dir = materialize_code_dir(self.CODE, "mat_test_", None)
        try:
            assert os.path.isfile(os.path.join(temp_dir, "index.html"))
            assert not os.path.exists(os.path.join(temp_dir, "assets"))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_source_dir_without_assets_works(self, tmp_path):
        """(c) a source_dir lacking assets/ is skipped without error."""
        output_dir = tmp_path / "output"
        output_dir.mkdir()
        temp_dir = materialize_code_dir(self.CODE, "mat_test_", str(output_dir))
        try:
            assert os.path.isfile(os.path.join(temp_dir, "index.html"))
            assert not os.path.exists(os.path.join(temp_dir, "assets"))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_copytree_fallback_when_symlink_fails(self, tmp_path):
        """If os.symlink raises, assets are copied instead (still resolvable)."""
        output_dir = _write_output_dir_with_assets(tmp_path, self.CODE["html"])

        with patch("os.symlink", side_effect=OSError("no symlink privilege")):
            temp_dir = materialize_code_dir(self.CODE, "mat_test_", str(output_dir))
        try:
            asset_path = os.path.join(temp_dir, "assets", "img1.png")
            assert os.path.isfile(asset_path)
            # Copied, not linked.
            assert not os.path.islink(os.path.join(temp_dir, "assets"))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        assert (output_dir / "assets" / "img1.png").is_file()

    @pytest.mark.asyncio
    async def test_asset_coverage_parity_between_output_dir_and_temp(self, tmp_path):
        """(b) PARITY: evaluating the same code in the real output_dir and in a
        materialized temp dir yields the SAME asset_coverage (and CFS), because
        the asset existence check resolves in both. Rendering is stubbed; the
        asset existence check runs against real files."""
        from app.services.replicator import evaluation as eval_mod

        html = '<html><body><img src="assets/img1.png"></body></html>'
        output_dir = _write_output_dir_with_assets(tmp_path, html)

        # 8x8 target screenshot (big enough for default sectioning).
        from PIL import Image
        screenshot = tmp_path / "shot.png"
        Image.new("RGB", (8, 8), (200, 200, 200)).save(str(screenshot))

        code = {"html": html, "css": "", "js": ""}
        temp_dir = materialize_code_dir(code, "parity_test_", str(output_dir))
        try:
            with patch.object(
                eval_mod, "render_page", new=AsyncMock(return_value=_tiny_png_bytes())
            ):
                ev_out = await eval_mod.evaluate(str(output_dir), str(screenshot), None)
                ev_tmp = await eval_mod.evaluate(temp_dir, str(screenshot), None)

            # Both resolve the asset -> identical (full) coverage and equal CFS.
            assert ev_out.asset_coverage == ev_tmp.asset_coverage == 100.0
            assert ev_out.cfs == ev_tmp.cfs
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_evaluate_candidate_materializes_assets(self, tmp_path):
        """The runner's candidate evaluation path exposes assets/ to the
        evaluator (the case_05 bug: it previously did not)."""
        runner = _make_runner()
        output_dir = _write_output_dir_with_assets(
            tmp_path, '<html><img src="assets/img1.png"></html>'
        )

        seen: dict = {}

        def _capture(generated_dir, *args, **kwargs):
            seen["dir"] = generated_dir
            seen["asset_exists"] = os.path.isfile(
                os.path.join(generated_dir, "assets", "img1.png")
            )
            return _make_eval(80.0, [80.0])

        with patch(
            "app.services.replicator_runner.evaluate",
            new=AsyncMock(side_effect=_capture),
        ):
            result = await runner._evaluate_candidate(
                {"html": '<html><img src="assets/img1.png"></html>', "css": "", "js": ""},
                "/fake/shot.png",
                None,
                section_boundaries=None,
                mask_regions=None,
                stage="verify_1",
                assets_source_dir=str(output_dir),
            )

        assert result is not None
        assert seen["asset_exists"] is True
        assert seen["dir"] != str(output_dir)
        # Temp dir cleaned up; original assets survive.
        assert not os.path.exists(seen["dir"])
        assert (output_dir / "assets" / "img1.png").is_file()

    @pytest.mark.asyncio
    async def test_render_and_crop_band_materializes_assets(self, tmp_path):
        """The 'current' tile rendering path also exposes assets/ so the tile
        shown to Claude is not full of 404 image placeholders."""
        runner = _make_runner()
        output_dir = _write_output_dir_with_assets(
            tmp_path, '<html><img src="assets/img1.png"></html>'
        )
        from PIL import Image
        screenshot = tmp_path / "shot.png"
        Image.new("RGB", (8, 8), (200, 200, 200)).save(str(screenshot))

        seen: dict = {}

        def _capture_render(html_dir, viewport_width):
            seen["asset_exists"] = os.path.isfile(
                os.path.join(html_dir, "assets", "img1.png")
            )
            return _tiny_png_bytes()

        with patch(
            "app.services.replicator_runner.render_page",
            new=AsyncMock(side_effect=_capture_render),
        ):
            rendered = await runner._render_and_crop_band(
                {"html": '<html><img src="assets/img1.png"></html>', "css": "", "js": ""},
                str(screenshot),
                None,
                0,
                assets_source_dir=str(output_dir),
            )

        assert rendered  # got PNG bytes back
        assert seen["asset_exists"] is True


# ---------------------------------------------------------------------------
# Full _execute flow (in-memory DB fixture)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def ratchet_db():
    """In-memory DB whose get_session is usable both directly and via patch."""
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


def _make_small_png(path: str) -> None:
    """Write a minimal valid 1x1 PNG (normal-sized, not full-page)."""
    import struct
    import zlib

    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data)
    ihdr = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc & 0xFFFFFFFF)
    raw_data = zlib.compress(b"\x00\xFF\xFF\xFF")
    idat_crc = zlib.crc32(b"IDAT" + raw_data)
    idat = struct.pack(">I", len(raw_data)) + b"IDAT" + raw_data + struct.pack(">I", idat_crc & 0xFFFFFFFF)
    iend_crc = zlib.crc32(b"IEND")
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc & 0xFFFFFFFF)
    with open(path, "wb") as f:
        f.write(signature + ihdr + idat + iend)


class _ClaudeLike:
    """Minimal stand-in that passes the isinstance(ClaudeImageGenerator) gate.

    The verify loop only calls generate_from_image (mocked) and, when patches
    are requested, request_patches (patched at the runner module level). We
    subclass ClaudeImageGenerator so the isinstance check is satisfied without
    constructing a real API client.
    """


@pytest_asyncio.fixture
async def seeded_job(ratchet_db, tmp_path):
    job_id = str(uuid.uuid4())
    input_folder = str(tmp_path / "input")
    output_dir = str(tmp_path / "output")
    os.makedirs(input_folder, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)

    screenshot_path = os.path.join(input_folder, "test_screenshot.png")
    _make_small_png(screenshot_path)

    async with ratchet_db() as session:
        job = ReplicationJobModel(
            id=job_id,
            input_folder=input_folder,
            output_dir=output_dir,
            model_type="claude",
            status=ReplicationStatus.PENDING,
            current_iteration=0,
        )
        session.add(job)
        await session.commit()

    return job_id, input_folder, output_dir, screenshot_path


def _make_claude_runner():
    """Runner whose image_generator is an actual ClaudeImageGenerator instance
    (so the verify loop's isinstance gate passes) but without a real client."""
    from app.services.replicator.claude_image_generator import ClaudeImageGenerator

    runner = _make_runner()
    runner.model_type = "claude"
    runner.extractor = MagicMock()
    runner.extractor.extract_from_image.return_value = {}
    runner.extractor.extract_from_html.return_value = {}
    gen = ClaudeImageGenerator.__new__(ClaudeImageGenerator)
    gen.model = "claude-opus-4-8"
    runner.image_generator = gen
    return runner, gen


def _common_execute_patches(screenshot_path):
    """The set of boundary patches shared by every _execute integration test."""
    return [
        patch("app.services.replicator_runner.find_screenshot", new=AsyncMock(return_value=screenshot_path)),
        patch("app.services.replicator_runner.read_html_file", new=AsyncMock(return_value=None)),
        patch("app.services.replicator_runner.find_video_file", new=AsyncMock(return_value=None)),
        patch("app.services.replicator_runner.read_url_file", new=AsyncMock(return_value=None)),
        patch("app.services.replicator_runner.find_source_html_path", new=AsyncMock(return_value=None)),
        # Analysis is Claude-only and best-effort; force "no assets".
        patch.object(ReplicatorRunner, "_safe_analyze", new=AsyncMock(return_value=None)),
        # Rendering is only reached when a patch is requested; return a tiny PNG.
        patch("app.services.replicator_runner.render_page", new=AsyncMock(return_value=_tiny_png_bytes())),
    ]


def _tiny_png_bytes() -> bytes:
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class TestExecuteVerifyLoop:
    @pytest.mark.asyncio
    async def test_pass_on_iteration_1_completes_and_traverses_verifying_1(
        self, ratchet_db, seeded_job
    ):
        """(a) initial eval already passes the threshold -> COMPLETED after
        traversing VERIFYING_1, with no patches requested."""
        job_id, _input_folder, output_dir, screenshot_path = seeded_job
        runner, _gen = _make_claude_runner()
        runner.image_generator.generate_from_image = AsyncMock(
            return_value={"html": "<html>ok</html>", "css": "body{}", "js": ""}
        )

        passing = _make_eval(90.0, [90.0, 90.0])
        request_patches_mock = AsyncMock()

        stack = _common_execute_patches(screenshot_path) + [
            patch("app.db_helpers.get_session", ratchet_db),
            patch("app.services.replicator_runner.evaluate", new=AsyncMock(return_value=passing)),
            patch("app.services.replicator_runner.request_patches", new=request_patches_mock),
        ]
        with _enter_all(stack):
            await runner._execute(job_id)

        job = await _fetch_job(ratchet_db, job_id)
        assert job.status == ReplicationStatus.COMPLETED
        # VERIFYING_1 was entered (current_iteration set to 1 and never reset).
        assert job.current_iteration == 1
        # No patch was requested because the pass condition was met.
        request_patches_mock.assert_not_awaited()

        metrics = json.loads(job.metrics_json)
        assert metrics["cfs"] == pytest.approx(90.0)
        # Only the initial iteration is recorded (no verify_N patch round).
        assert [it["stage"] for it in metrics["iterations"]] == ["initial"]
        # Usage/cost recorded.
        assert "usage" in metrics
        assert "estimated_cost_usd" in metrics

    @pytest.mark.asyncio
    async def test_regressive_patch_discarded_best_kept_completes_with_warnings(
        self, ratchet_db, seeded_job
    ):
        """(b) each round's patch regresses -> discarded; best kept for all
        MAX_VERIFY_ITERATIONS rounds -> COMPLETED_WITH_WARNINGS."""
        from app.config import settings
        from app.services.replicator.patcher import Patch

        job_id, _input_folder, output_dir, screenshot_path = seeded_job
        runner, _gen = _make_claude_runner()
        runner.image_generator.generate_from_image = AsyncMock(
            return_value={
                "html": '<section class="sec-0">initial-content</section>',
                "css": ".sec-0 { color: black; }",
                "js": "",
            }
        )

        # initial below threshold; every candidate is worse.
        initial = _make_eval(60.0, [60.0, 55.0])
        worse = _make_eval(50.0, [50.0, 45.0])
        # evaluate() is called: 1x initial + 1x per round candidate.
        eval_seq = [initial] + [worse] * settings.MAX_VERIFY_ITERATIONS
        eval_mock = AsyncMock(side_effect=eval_seq)

        # Each round: one patch that DOES apply (so the loop reaches the ratchet).
        def _apply(code, patches, ns):
            return (
                {"html": "<section class=\"sec-0\">worse</section>", "css": code["css"], "js": ""},
                [{"file": "html", "reason": "r", "applied": True, "rejected_reason": "", "deleted_lines": 0}],
            )

        request_patches_mock = AsyncMock(
            return_value=[Patch(file="html", search="initial-content", replace="worse", reason="r")]
        )

        stack = _common_execute_patches(screenshot_path) + [
            patch("app.db_helpers.get_session", ratchet_db),
            patch("app.services.replicator_runner.evaluate", new=eval_mock),
            patch("app.services.replicator_runner.request_patches", new=request_patches_mock),
            patch("app.services.replicator_runner.apply_patches", new=_apply),
        ]
        with _enter_all(stack):
            await runner._execute(job_id)

        job = await _fetch_job(ratchet_db, job_id)
        assert job.status == ReplicationStatus.COMPLETED_WITH_WARNINGS
        # All rounds ran; VERIFYING_3 was the last transition.
        assert job.current_iteration == settings.MAX_VERIFY_ITERATIONS

        metrics = json.loads(job.metrics_json)
        # best (initial) preserved as the final cfs.
        assert metrics["cfs"] == pytest.approx(60.0)
        verify_rounds = [it for it in metrics["iterations"] if it["stage"].startswith("verify_")]
        assert len(verify_rounds) == settings.MAX_VERIFY_ITERATIONS
        assert all(it["adopted"] is False for it in verify_rounds)

        # Output dir keeps the INITIAL content, never the discarded candidate.
        with open(os.path.join(output_dir, "index.html"), encoding="utf-8") as f:
            saved = f.read()
        assert "initial-content" in saved
        assert "worse" not in saved

    @pytest.mark.asyncio
    async def test_improving_patch_is_adopted_and_best_updated(
        self, ratchet_db, seeded_job
    ):
        """(c) an improving candidate is adopted; best is updated and persisted."""
        from app.services.replicator.patcher import Patch

        job_id, _input_folder, output_dir, screenshot_path = seeded_job
        runner, _gen = _make_claude_runner()
        runner.image_generator.generate_from_image = AsyncMock(
            return_value={
                "html": '<section class="sec-0">initial-content</section>',
                "css": ".sec-0 { color: black; }",
                "js": "",
            }
        )

        # initial below threshold; round-1 candidate passes the threshold so the
        # loop adopts it and then the pass condition ends the loop next round.
        initial = _make_eval(70.0, [70.0, 72.0])
        improved = _make_eval(90.0, [90.0, 92.0])
        eval_mock = AsyncMock(side_effect=[initial, improved])

        def _apply(code, patches, ns):
            return (
                {"html": '<section class="sec-0">improved-content</section>', "css": code["css"], "js": ""},
                [{"file": "html", "reason": "r", "applied": True, "rejected_reason": "", "deleted_lines": 0}],
            )

        request_patches_mock = AsyncMock(
            return_value=[Patch(file="html", search="initial-content", replace="improved-content", reason="r")]
        )

        stack = _common_execute_patches(screenshot_path) + [
            patch("app.db_helpers.get_session", ratchet_db),
            patch("app.services.replicator_runner.evaluate", new=eval_mock),
            patch("app.services.replicator_runner.request_patches", new=request_patches_mock),
            patch("app.services.replicator_runner.apply_patches", new=_apply),
        ]
        with _enter_all(stack):
            await runner._execute(job_id)

        job = await _fetch_job(ratchet_db, job_id)
        assert job.status == ReplicationStatus.COMPLETED

        metrics = json.loads(job.metrics_json)
        assert metrics["cfs"] == pytest.approx(90.0)
        verify_rounds = [it for it in metrics["iterations"] if it["stage"].startswith("verify_")]
        assert len(verify_rounds) == 1
        assert verify_rounds[0]["adopted"] is True
        assert verify_rounds[0]["patches_applied"] == 1
        # similarity_score reflects the adopted candidate.
        assert job.similarity_score == pytest.approx(90.0)

        # Adopted content persisted.
        with open(os.path.join(output_dir, "index.html"), encoding="utf-8") as f:
            saved = f.read()
        assert "improved-content" in saved

    @pytest.mark.asyncio
    async def test_zero_applicable_patches_stops_loop_immediately(
        self, ratchet_db, seeded_job
    ):
        """(e) when no patch applies, the loop stops after one round (records the
        stop reason) and completes with warnings (threshold unmet)."""
        from app.services.replicator.patcher import Patch

        job_id, _input_folder, output_dir, screenshot_path = seeded_job
        runner, _gen = _make_claude_runner()
        runner.image_generator.generate_from_image = AsyncMock(
            return_value={
                "html": '<section class="sec-0">initial-content</section>',
                "css": ".sec-0 { color: black; }",
                "js": "",
            }
        )

        initial = _make_eval(60.0, [60.0, 55.0])
        # evaluate is only called once (initial); no candidate is evaluated
        # because no patch applies.
        eval_mock = AsyncMock(side_effect=[initial])

        def _apply(code, patches, ns):
            # All patches rejected (e.g. search not found).
            return code, [{"file": "html", "reason": "r", "applied": False, "rejected_reason": "search string not found (0 matches)", "deleted_lines": 0}]

        request_patches_mock = AsyncMock(
            return_value=[Patch(file="html", search="does-not-exist", replace="x", reason="r")]
        )

        stack = _common_execute_patches(screenshot_path) + [
            patch("app.db_helpers.get_session", ratchet_db),
            patch("app.services.replicator_runner.evaluate", new=eval_mock),
            patch("app.services.replicator_runner.request_patches", new=request_patches_mock),
            patch("app.services.replicator_runner.apply_patches", new=_apply),
        ]
        with _enter_all(stack):
            await runner._execute(job_id)

        job = await _fetch_job(ratchet_db, job_id)
        assert job.status == ReplicationStatus.COMPLETED_WITH_WARNINGS
        # Only VERIFYING_1 was entered before stopping.
        assert job.current_iteration == 1

        metrics = json.loads(job.metrics_json)
        verify_rounds = [it for it in metrics["iterations"] if it["stage"].startswith("verify_")]
        assert len(verify_rounds) == 1
        assert verify_rounds[0]["patches_applied"] == 0
        assert "no patches applied" in verify_rounds[0]["reason"]
        # request_patches was called exactly once (loop did not spin again).
        request_patches_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unmeasurable_evaluation_still_completes_no_metrics(
        self, ratchet_db, seeded_job
    ):
        """When evaluate() raises everywhere, the job still reaches a terminal
        state; no CFS is persisted but usage is still recorded."""
        job_id, _input_folder, output_dir, screenshot_path = seeded_job
        runner, _gen = _make_claude_runner()
        runner.image_generator.generate_from_image = AsyncMock(
            return_value={"html": "<html>initial</html>", "css": "", "js": ""}
        )
        request_patches_mock = AsyncMock()

        stack = _common_execute_patches(screenshot_path) + [
            patch("app.db_helpers.get_session", ratchet_db),
            patch("app.services.replicator_runner.evaluate", new=AsyncMock(side_effect=RuntimeError("no playwright"))),
            patch("app.services.replicator_runner.request_patches", new=request_patches_mock),
        ]
        with _enter_all(stack):
            await runner._execute(job_id)

        job = await _fetch_job(ratchet_db, job_id)
        assert job.status in (ReplicationStatus.COMPLETED, ReplicationStatus.COMPLETED_WITH_WARNINGS)
        # No measurable evaluation -> no patch was requested.
        request_patches_mock.assert_not_awaited()
        # metrics_json holds usage even though CFS is absent.
        if job.metrics_json:
            metrics = json.loads(job.metrics_json)
            assert "cfs" not in metrics
            assert "usage" in metrics


# ---------------------------------------------------------------------------
# Brush-up (post_generation_url_refinement) ratchet — unchanged by task_010
# ---------------------------------------------------------------------------


class TestBrushupRatchet:
    @pytest.mark.asyncio
    async def test_regressive_brushup_candidate_is_discarded(self, tmp_path):
        from app.services.replicator import refinement as refinement_mod

        output_dir = tmp_path / "output"
        output_dir.mkdir()
        html_file = output_dir / "index.html"
        css_file = output_dir / "styles.css"
        js_file = output_dir / "script.js"
        html_file.write_text("<html>original</html>", encoding="utf-8")
        css_file.write_text("body{color:blue}", encoding="utf-8")
        js_file.write_text("", encoding="utf-8")

        job_id = str(uuid.uuid4())
        before_eval = _make_eval(80.0, [80.0, 80.0])
        after_eval = _make_eval(70.0, [70.0, 70.0])
        eval_mock = AsyncMock(side_effect=[before_eval, after_eval])

        with patch.object(refinement_mod, "evaluate", eval_mock), \
             patch.object(refinement_mod, "get_replication_job", new=AsyncMock(return_value=None)), \
             patch.object(refinement_mod, "update_replication_metrics", new=AsyncMock()), \
             patch(
                 "app.services.replicator.file_resolver.find_source_html_path",
                 new=AsyncMock(return_value=None),
             ):
            adopted = await refinement_mod._ratchet_apply_brushup(
                job_id=job_id,
                output_dir=str(output_dir),
                screenshot_path=str(tmp_path / "fake_screenshot.png"),
                candidate_html="<html>worse-brushup</html>",
                candidate_css="body{color:green}",
                candidate_js="",
                html_file=str(html_file),
                css_file=str(css_file),
                js_file=str(js_file),
            )

        assert adopted is False
        assert html_file.read_text(encoding="utf-8") == "<html>original</html>"
        assert css_file.read_text(encoding="utf-8") == "body{color:blue}"

    @pytest.mark.asyncio
    async def test_improving_brushup_candidate_is_adopted(self, tmp_path):
        from app.services.replicator import refinement as refinement_mod

        output_dir = tmp_path / "output"
        output_dir.mkdir()
        html_file = output_dir / "index.html"
        css_file = output_dir / "styles.css"
        js_file = output_dir / "script.js"
        html_file.write_text("<html>original</html>", encoding="utf-8")
        css_file.write_text("body{color:blue}", encoding="utf-8")
        js_file.write_text("", encoding="utf-8")

        job_id = str(uuid.uuid4())
        before_eval = _make_eval(70.0, [70.0, 70.0])
        after_eval = _make_eval(85.0, [85.0, 90.0])
        eval_mock = AsyncMock(side_effect=[before_eval, after_eval])

        with patch.object(refinement_mod, "evaluate", eval_mock), \
             patch.object(refinement_mod, "get_replication_job", new=AsyncMock(return_value=None)), \
             patch.object(refinement_mod, "update_replication_metrics", new=AsyncMock()), \
             patch(
                 "app.services.replicator.file_resolver.find_source_html_path",
                 new=AsyncMock(return_value=None),
             ):
            adopted = await refinement_mod._ratchet_apply_brushup(
                job_id=job_id,
                output_dir=str(output_dir),
                screenshot_path=str(tmp_path / "fake_screenshot.png"),
                candidate_html="<html>better-brushup</html>",
                candidate_css="body{color:green}",
                candidate_js="",
                html_file=str(html_file),
                css_file=str(css_file),
                js_file=str(js_file),
            )

        assert adopted is True
        assert html_file.read_text(encoding="utf-8") == "<html>better-brushup</html>"
        assert css_file.read_text(encoding="utf-8") == "body{color:green}"

    @pytest.mark.asyncio
    async def test_brushup_candidate_is_evaluated_with_assets(self, tmp_path):
        """The brush-up candidate temp dir carries the job's assets/ so it is
        not systematically under-scored versus the output_dir baseline."""
        from app.services.replicator import refinement as refinement_mod

        output_dir = _write_output_dir_with_assets(
            tmp_path, '<html><img src="assets/img1.png"></html>'
        )
        html_file = output_dir / "index.html"
        css_file = output_dir / "styles.css"
        js_file = output_dir / "script.js"

        job_id = str(uuid.uuid4())
        calls: list = []

        def _capture(generated_dir, *args, **kwargs):
            calls.append({
                "dir": str(generated_dir),
                "asset_exists": os.path.isfile(
                    os.path.join(str(generated_dir), "assets", "img1.png")
                ),
            })
            # before (output_dir) then after (candidate temp dir).
            return _make_eval(80.0, [80.0]) if len(calls) == 1 else _make_eval(85.0, [85.0])

        with patch.object(refinement_mod, "evaluate", new=AsyncMock(side_effect=_capture)), \
             patch.object(refinement_mod, "get_replication_job", new=AsyncMock(return_value=None)), \
             patch.object(refinement_mod, "update_replication_metrics", new=AsyncMock()), \
             patch(
                 "app.services.replicator.file_resolver.find_source_html_path",
                 new=AsyncMock(return_value=None),
             ):
            adopted = await refinement_mod._ratchet_apply_brushup(
                job_id=job_id,
                output_dir=str(output_dir),
                screenshot_path=str(tmp_path / "fake_screenshot.png"),
                candidate_html='<html><img src="assets/img1.png">better</html>',
                candidate_css="body{color:green}",
                candidate_js="",
                html_file=str(html_file),
                css_file=str(css_file),
                js_file=str(js_file),
            )

        assert adopted is True
        assert len(calls) == 2
        # Baseline evaluated in output_dir; candidate in a DIFFERENT temp dir.
        assert calls[1]["dir"] != calls[0]["dir"]
        # PARITY: the candidate temp dir also resolves the asset.
        assert calls[0]["asset_exists"] is True
        assert calls[1]["asset_exists"] is True
        # Original assets survive the temp-dir cleanup.
        assert (output_dir / "assets" / "img1.png").is_file()


# ---------------------------------------------------------------------------
# task_011: brush-up uses the REAL live page as ground truth + patch loop
# ---------------------------------------------------------------------------


def _claude_generator():
    from app.services.replicator.claude_image_generator import ClaudeImageGenerator

    gen = ClaudeImageGenerator.__new__(ClaudeImageGenerator)
    gen.model = "claude-opus-4-8"
    return gen


class TestBrushupRealDom:
    def _seed_output(self, tmp_path):
        output_dir = _write_output_dir_with_assets(
            tmp_path,
            '<section class="sec-0"><h1>Top</h1></section>\n'
            '<section class="sec-1"><img src="assets/img1.png"></section>',
        )
        (output_dir / "styles.css").write_text(
            ".sec-0 h1 { color: black; }\n.sec-1 img { width: 100px; }", encoding="utf-8"
        )
        return output_dir

    @pytest.mark.asyncio
    async def test_live_page_screenshot_becomes_target(self, ratchet_db, tmp_path):
        """The live-scraped screenshot is used as the evaluation target (real
        DOM), and a patch loop (not full regeneration) runs against it."""
        from PIL import Image

        from app.services.replicator import refinement as refinement_mod
        from app.services.replicator.patcher import Patch

        output_dir = self._seed_output(tmp_path)
        job_id = str(uuid.uuid4())

        async with ratchet_db() as session:
            session.add(ReplicationJobModel(
                id=job_id, input_folder=str(tmp_path), output_dir=str(output_dir),
                model_type="claude", status=ReplicationStatus.COMPLETED, current_iteration=0,
            ))
            await session.commit()

        captured = {}

        async def _fake_capture(self, url, screenshot_path, timeout=30000):
            # Simulate the live page: write a real PNG to the requested path.
            Image.new("RGB", (400, 600), (10, 20, 30)).save(screenshot_path)
            captured["url"] = url
            captured["path"] = screenshot_path
            return {"screenshot_path": screenshot_path, "html": "<html></html>"}

        eval_targets = []

        async def _fake_evaluate(gen_dir, target, *a, **k):
            # Key off which dir is evaluated: output_dir = before (70), any temp
            # candidate dir = after (85, a genuine improvement).
            eval_targets.append(target)
            if os.path.abspath(str(gen_dir)) == os.path.abspath(str(output_dir)):
                return _make_eval(70.0, [70.0, 72.0])
            return _make_eval(85.0, [85.0, 86.0])

        req_mock = AsyncMock(
            return_value=[Patch(file="css", search="color: black;", replace="color: navy;", reason="r")]
        )

        with patch("app.services.replicator.refinement.get_session", ratchet_db), \
             patch.object(refinement_mod, "get_replication_job", new=AsyncMock(return_value=None)), \
             patch.object(refinement_mod, "update_replication_metrics", new=AsyncMock()), \
             patch("app.services.replicator.site_scraper.SiteScraper.capture_page", new=_fake_capture), \
             patch("app.services.replicator.evaluation.render_page", new=AsyncMock(return_value=_tiny_png_bytes())), \
             patch("app.services.replicator.refinement.evaluate", new=_fake_evaluate), \
             patch("app.services.replicator.patcher.request_patches", new=req_mock), \
             patch(
                 "app.services.replicator.file_resolver.find_source_html_path",
                 new=AsyncMock(return_value=None),
             ):
            adopted = await refinement_mod.post_generation_url_refinement(
                _claude_generator(),
                job_id,
                AsyncMock(return_value=str(tmp_path / "stored.png")),
                AsyncMock(return_value="https://example.com"),
            )

        # The live page was captured and its screenshot used as the target.
        assert captured["url"] == "https://example.com"
        assert eval_targets, "evaluate was never called"
        assert all(t == captured["path"] for t in eval_targets), (
            "brush-up must evaluate against the LIVE screenshot, not the stored one"
        )
        # request_patches (patch loop) was used — NOT full regeneration.
        req_mock.assert_awaited()
        assert adopted is True

    @pytest.mark.asyncio
    async def test_scrape_failure_falls_back_to_stored_screenshot(self, ratchet_db, tmp_path):
        """When capture_page raises, the stored screenshot is used as target and
        the patch loop still runs."""
        from PIL import Image

        from app.services.replicator import refinement as refinement_mod
        from app.services.replicator.patcher import Patch

        output_dir = self._seed_output(tmp_path)
        stored = tmp_path / "stored.png"
        Image.new("RGB", (400, 600), (5, 5, 5)).save(str(stored))
        job_id = str(uuid.uuid4())

        async with ratchet_db() as session:
            session.add(ReplicationJobModel(
                id=job_id, input_folder=str(tmp_path), output_dir=str(output_dir),
                model_type="claude", status=ReplicationStatus.COMPLETED, current_iteration=0,
            ))
            await session.commit()

        async def _boom_capture(self, url, screenshot_path, timeout=30000):
            raise RuntimeError("offline")

        eval_targets = []

        async def _fake_evaluate(gen_dir, target, *a, **k):
            eval_targets.append(target)
            if os.path.abspath(str(gen_dir)) == os.path.abspath(str(output_dir)):
                return _make_eval(70.0, [70.0, 72.0])
            return _make_eval(85.0, [85.0, 86.0])

        req_mock = AsyncMock(
            return_value=[Patch(file="css", search="color: black;", replace="color: navy;", reason="r")]
        )

        with patch("app.services.replicator.refinement.get_session", ratchet_db), \
             patch.object(refinement_mod, "get_replication_job", new=AsyncMock(return_value=None)), \
             patch.object(refinement_mod, "update_replication_metrics", new=AsyncMock()), \
             patch("app.services.replicator.site_scraper.SiteScraper.capture_page", new=_boom_capture), \
             patch("app.services.replicator.evaluation.render_page", new=AsyncMock(return_value=_tiny_png_bytes())), \
             patch("app.services.replicator.refinement.evaluate", new=_fake_evaluate), \
             patch("app.services.replicator.patcher.request_patches", new=req_mock), \
             patch(
                 "app.services.replicator.file_resolver.find_source_html_path",
                 new=AsyncMock(return_value=None),
             ):
            adopted = await refinement_mod.post_generation_url_refinement(
                _claude_generator(),
                job_id,
                AsyncMock(return_value=str(stored)),
                AsyncMock(return_value="https://example.com"),
            )

        # Fell back to the stored screenshot as the target.
        assert eval_targets and all(t == str(stored) for t in eval_targets)
        assert adopted is True

    @pytest.mark.asyncio
    async def test_non_claude_generator_is_noop(self, ratchet_db, tmp_path):
        """A non-Claude generator cannot request patches -> brush-up is a no-op."""
        from app.services.replicator import refinement as refinement_mod

        output_dir = self._seed_output(tmp_path)
        job_id = str(uuid.uuid4())
        async with ratchet_db() as session:
            session.add(ReplicationJobModel(
                id=job_id, input_folder=str(tmp_path), output_dir=str(output_dir),
                model_type="gemini", status=ReplicationStatus.COMPLETED, current_iteration=0,
            ))
            await session.commit()

        with patch("app.services.replicator.refinement.get_session", ratchet_db):
            adopted = await refinement_mod.post_generation_url_refinement(
                MagicMock(),  # not a ClaudeImageGenerator
                job_id,
                AsyncMock(return_value=str(tmp_path / "stored.png")),
                AsyncMock(return_value="https://example.com"),
            )
        assert adopted is False

    @pytest.mark.asyncio
    async def test_brushup_ratchet_rejects_section_regression(self, ratchet_db, tmp_path):
        """Even with the tolerance band, brush-up discards a candidate that drops
        a section more than the tolerance below the pre-brush-up floor (other
        sections must not be sacrificed)."""
        from PIL import Image

        from app.services.replicator import refinement as refinement_mod
        from app.services.replicator.patcher import Patch

        output_dir = self._seed_output(tmp_path)
        job_id = str(uuid.uuid4())
        async with ratchet_db() as session:
            session.add(ReplicationJobModel(
                id=job_id, input_folder=str(tmp_path), output_dir=str(output_dir),
                model_type="claude", status=ReplicationStatus.COMPLETED, current_iteration=0,
            ))
            await session.commit()

        async def _fake_capture(self, url, screenshot_path, timeout=30000):
            Image.new("RGB", (400, 600), (10, 20, 30)).save(screenshot_path)
            return {"screenshot_path": screenshot_path}

        # before (output_dir) then after (candidate): CFS rises but section 1
        # collapses (72 -> 60, -12 >> tolerance) -> must be rejected.
        async def _fake_evaluate(gen_dir, target, *a, **k):
            if os.path.abspath(str(gen_dir)) == os.path.abspath(str(output_dir)):
                return _make_eval(70.0, [70.0, 72.0])
            return _make_eval(74.0, [88.0, 60.0])

        req_mock = AsyncMock(
            return_value=[Patch(file="css", search="width: 100px;", replace="width: 999px;", reason="r")]
        )

        original_css = (output_dir / "styles.css").read_text(encoding="utf-8")

        with patch("app.services.replicator.refinement.get_session", ratchet_db), \
             patch.object(refinement_mod, "get_replication_job", new=AsyncMock(return_value=None)), \
             patch.object(refinement_mod, "update_replication_metrics", new=AsyncMock()), \
             patch("app.services.replicator.site_scraper.SiteScraper.capture_page", new=_fake_capture), \
             patch("app.services.replicator.evaluation.render_page", new=AsyncMock(return_value=_tiny_png_bytes())), \
             patch("app.services.replicator.refinement.evaluate", new=_fake_evaluate), \
             patch("app.services.replicator.patcher.request_patches", new=req_mock), \
             patch(
                 "app.services.replicator.file_resolver.find_source_html_path",
                 new=AsyncMock(return_value=None),
             ):
            adopted = await refinement_mod.post_generation_url_refinement(
                _claude_generator(),
                job_id,
                AsyncMock(return_value=str(tmp_path / "stored.png")),
                AsyncMock(return_value="https://example.com"),
            )

        assert adopted is False
        # output_dir CSS was NOT overwritten by the regressive candidate.
        assert (output_dir / "styles.css").read_text(encoding="utf-8") == original_css


# ---------------------------------------------------------------------------
# Removal of the full-regeneration path (task_010)
# ---------------------------------------------------------------------------


class TestFullRegenerationRemoved:
    def test_refine_generated_code_is_gone(self):
        import app.services.replicator.refinement as refinement_mod
        assert not hasattr(refinement_mod, "refine_generated_code")

    def test_runner_no_longer_imports_refine_generated_code(self):
        import inspect

        import app.services.replicator_runner as runner_mod
        source = inspect.getsource(runner_mod)
        assert "refine_generated_code" not in source


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _enter_all(context_managers):
    """Enter a list of context managers via an ExitStack-like helper."""
    from contextlib import ExitStack

    stack = ExitStack()
    for cm in context_managers:
        stack.enter_context(cm)
    return stack


async def _fetch_job(db_factory, job_id):
    async with db_factory() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        return result.scalar_one()
