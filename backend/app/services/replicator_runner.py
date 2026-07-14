"""
Site replication runner (orchestrator).

Controls the overall flow of replication jobs.
Generates HTML/CSS/JS from screenshot images in a folder.

File resolution, analysis, and refinement are delegated to:
  - replicator.file_resolver
  - replicator.analysis
  - replicator.refinement
"""
import asyncio
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from typing import Optional, cast

import aiofiles

from app.config import settings
from app.db_helpers import (
    get_replication_job,
    update_replication_files,
    update_replication_metrics,
    update_replication_status,
)
from app.models import ReplicationStatus
from app.services.pubsub import cleanup_job
from app.services.replicator import MultiSectionGenerator, create_image_generator
from app.services.replicator.analysis import analyze_screenshot_structured
from app.services.replicator.assets import (
    AssetItem,
    build_assets,
    build_assets_manifest_block,
)
from app.services.replicator.base_image_generator import ImageGenerationError
from app.services.replicator.claude_image_generator import (
    estimate_cost_usd,
    get_usage_totals,
    reset_usage_totals,
)
from app.services.replicator.design_extractor import DesignExtractor
from app.services.replicator.evaluation import EvalResult, evaluate, render_page
from app.services.replicator.file_resolver import (
    find_screenshot,
    find_source_html_path,
    find_video_file,
    read_html_file,
    read_url_file,
)
from app.services.replicator.multi_section_generator import (
    _page_title_from_page_spec,
    scope_section_result,
)
from app.services.replicator.page_spec import PageSpec, build_page_spec
from app.services.replicator.patcher import apply_patches, request_patches
from app.services.replicator.refinement import (
    post_generation_url_refinement as _post_generation_url_refinement,
)
from app.services.replicator.schemas import AnalysisResult
from app.services.replicator.section_pipeline import (
    SectionPlan,
    assemble,
    build_tokens_css,
    plan_sections,
    token_var_names,
)

logger = logging.getLogger(__name__)

# Concurrency limit
MAX_CONCURRENT_JOBS = 2
_semaphore = asyncio.Semaphore(MAX_CONCURRENT_JOBS)


def _sections_within_floor(after: list, floor: list, tolerance: float) -> bool:
    """Return True iff every section score in `after` stays within `tolerance`
    of the matching `floor` score, i.e. after[i] >= floor[i] - tolerance for all
    i (index-aligned). A mismatched section count is treated as non-comparable
    and rejected.

    `floor` is the ABSOLUTE reference (the initial generation's section scores),
    not the previous step's — this prevents cumulative drift across iterations
    (each step may dip a hair, but the total dip from the start is bounded by
    `tolerance`, which guarantees the mole-whacking (10-20pt) regressions the
    user disliked can never be adopted).
    """
    if len(after) != len(floor):
        return False
    return all(a >= f - tolerance for f, a in zip(floor, after))


def _ratchet_ok(
    best: EvalResult,
    after: EvalResult,
    initial: EvalResult,
    *,
    cfs_margin: Optional[float] = None,
    section_tolerance: Optional[float] = None,
) -> bool:
    """task_010 ratchet with a tolerance band (case_05 fix).

    Adopt `after` only if ALL hold:
      - after / best / initial all have the SAME section count (else reject);
      - after.cfs >= best.cfs + cfs_margin  (a MEANINGFUL net gain this step,
        so pure measurement-noise "improvements" are not adopted);
      - every section i: after.visual_sections[i] >=
        initial.visual_sections[i] - section_tolerance  (never drop more than
        the noise floor below the STARTING scores — the anti-mole-whacking
        guarantee, measured against `initial` so per-step dips cannot accumulate
        past the tolerance).

    cfs_margin / section_tolerance default to settings.RATCHET_CFS_ADOPT_MARGIN /
    settings.RATCHET_SECTION_TOLERANCE.
    """
    margin = settings.RATCHET_CFS_ADOPT_MARGIN if cfs_margin is None else cfs_margin
    tolerance = (
        settings.RATCHET_SECTION_TOLERANCE if section_tolerance is None else section_tolerance
    )
    # Section counts must all agree (best is compared too so a changed split is
    # never silently accepted).
    if not (len(after.visual_sections) == len(best.visual_sections) == len(initial.visual_sections)):
        return False
    if after.cfs < best.cfs + margin:
        return False
    return _sections_within_floor(after.visual_sections, initial.visual_sections, tolerance)


def _extract_section_html(html: str, section_index: int) -> str:
    """Extract the `<section class="sec-{i}">...</section>` block from assembled
    HTML via a balanced-tag scan (simple string processing).

    Returns the whole block (including the opening/closing <section> tags), or
    "" if not found. Handles nested <section> elements with a depth counter.
    """
    ns = f'sec-{section_index}'
    # Find the opening tag whose class attribute contains sec-{i}.
    open_re = re.compile(
        r'<section\b[^>]*\bclass\s*=\s*(["\'])[^"\']*\b' + re.escape(ns) + r'\b[^"\']*\1[^>]*>',
        re.IGNORECASE,
    )
    m = open_re.search(html)
    if not m:
        return ""
    start = m.start()
    # Walk forward counting <section ...> / </section> to find the match.
    section_tag_re = re.compile(r'<\s*(/?)\s*section\b', re.IGNORECASE)
    depth = 0
    pos = start
    for tag in section_tag_re.finditer(html, start):
        is_close = tag.group(1) == "/"
        if is_close:
            depth -= 1
            if depth == 0:
                # Include up to the end of this closing tag ('>').
                close_end = html.find(">", tag.end())
                if close_end == -1:
                    return html[start:]
                return html[start:close_end + 1]
        else:
            depth += 1
        pos = tag.end()
    return html[start:pos]


def _extract_section_css(css: str, section_index: int) -> str:
    """Extract the top-level CSS rules that reference `.sec-{i}` (plus :root)
    from the assembled CSS.

    Uses section_pipeline's top-level block splitter so nested @media blocks and
    braces are handled. Returns the concatenated matching blocks (source-order),
    or "" if none.
    """
    from app.services.replicator.section_pipeline import _split_top_level_blocks

    ns_sel = f'.sec-{section_index}'
    parts: list[str] = []
    for prelude, body, kind in _split_top_level_blocks(css):
        if kind == "at-statement":
            continue
        if kind == "at-nested":
            # Keep the @media wrapper only if its body references this ns.
            if ns_sel in body:
                parts.append(f"{prelude} {{\n{body}\n}}")
            continue
        if kind == "at-passthrough":
            continue
        # Normal rule (or :root).
        if prelude == ":root":
            parts.append(f":root {{{body}}}")
            continue
        if ns_sel in prelude:
            parts.append(f"{prelude} {{{body}}}")
    return "\n\n".join(parts)


def _extract_section_js(js: str, section_index: int) -> str:
    """Extract the IIFE for section `sec-{i}` from the assembled JS.

    wrap_js_iife emits `(function() {{ /* sec-{i} */\\n...\\n}})();`. Locate the
    `/* sec-{i} */` marker, back up to the enclosing `(function`, and read to the
    matching `})();` via a balanced-brace scan. Returns "" if not found.
    """
    marker = f"/* sec-{section_index} */"
    marker_pos = js.find(marker)
    if marker_pos == -1:
        return ""
    open_pos = js.rfind("(function", 0, marker_pos)
    if open_pos == -1:
        open_pos = js.rfind("(", 0, marker_pos)
        if open_pos == -1:
            return ""
    # Find the first '{' at/after open_pos and scan balanced braces.
    brace_start = js.find("{", open_pos)
    if brace_start == -1:
        return ""
    depth = 0
    i = brace_start
    n = len(js)
    while i < n:
        c = js[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                # Include a trailing ")();" if present.
                tail = js[i + 1:i + 6]
                extra = 0
                for ch in tail:
                    if ch in ")(;":
                        extra += 1
                    else:
                        break
                return js[open_pos:i + 1 + extra]
        i += 1
    return js[open_pos:]


def _extract_section_fragment(code: dict, section_index: int) -> dict:
    """Extract the {html, css, js} fragment for a single section from assembled
    code (task_010). Empty strings when a fragment cannot be located."""
    return {
        "html": _extract_section_html(code.get("html", ""), section_index),
        "css": _extract_section_css(code.get("css", ""), section_index),
        "js": _extract_section_js(code.get("js", ""), section_index),
    }


def materialize_code_dir(
    code: dict, temp_prefix: str, source_dir: Optional[str] = None
) -> str:
    """Write a code dict into a fresh temp dir AND make the job's assets/
    available there, so rendering/evaluating the temp dir behaves identically
    to the real output_dir.

    Generated HTML references images via relative `assets/...` paths. A temp
    dir without assets/ renders with every image 404ed (visual score drops)
    and fails the asset_coverage existence check (task_008), which made every
    verify-loop / brush-up candidate score ~10pt below `best` and caused the
    ratchet to reject all of them (observed in the case_05 smoke, job 954e1d90).

    Args:
        code: {"html", "css", "js"} dict, written as index.html/styles.css/script.js.
        temp_prefix: tempfile.mkdtemp prefix (e.g. "verify_eval_").
        source_dir: The job's output directory. If it contains an `assets/`
            subdirectory, it is exposed at `{temp}/assets` via os.symlink
            (absolute target), falling back to shutil.copytree when symlinking
            fails (e.g. missing privilege). None, or a source_dir without
            assets/, simply skips this step (previous behavior).

    Returns:
        The temp dir path. The caller removes it with shutil.rmtree; rmtree
        unlinks a symlink entry without descending into it, so the original
        assets survive cleanup.

    Note:
        Synchronous (small writes + one symlink). Call via asyncio.to_thread
        from async code.
    """
    temp_dir = tempfile.mkdtemp(prefix=temp_prefix)
    with open(os.path.join(temp_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(code.get("html", ""))
    with open(os.path.join(temp_dir, "styles.css"), "w", encoding="utf-8") as f:
        f.write(code.get("css", ""))
    with open(os.path.join(temp_dir, "script.js"), "w", encoding="utf-8") as f:
        f.write(code.get("js", ""))

    if source_dir:
        assets_src = os.path.join(os.path.abspath(source_dir), "assets")
        if os.path.isdir(assets_src):
            assets_dst = os.path.join(temp_dir, "assets")
            try:
                os.symlink(assets_src, assets_dst)
            except OSError as symlink_err:
                logger.warning(
                    "Symlinking assets into %s failed (%s); falling back to copy",
                    temp_dir, symlink_err,
                )
                try:
                    shutil.copytree(assets_src, assets_dst)
                except Exception as copy_err:  # noqa: BLE001 - assets are best-effort
                    logger.warning(
                        "Copying assets into %s also failed (%s); evaluating without assets",
                        temp_dir, copy_err,
                    )
    return temp_dir


def _css_violation_note(section_index: int, warnings: list[str]) -> str:
    """task_009: prompt suffix pointing out CSS namespace violations for a
    single-shot regeneration."""
    joined = "; ".join(warnings)
    return (
        f"\n\n## 【重要】CSS名前空間違反の指摘\n"
        f"前回の出力で一部の CSS ルールが名前空間 `.sec-{section_index}` へ変換できず"
        f"破棄されました（{joined}）。全ての CSS セレクタを必ず `.sec-{section_index}` 配下で"
        f"記述し直してください（`body`/`html`/`*` などのグローバルセレクタは使わない）。"
    )


def _failed_section_placeholder(section_index: int, message: str) -> dict:
    """task_009: namespaced placeholder for a failed section (already scoped so
    the deterministic assembler can concatenate it without leaking selectors)."""
    ns = f"sec-{section_index}"
    safe = message.replace("<", "&lt;").replace(">", "&gt;")
    return {
        "html": (
            f'<section class="{ns}">\n'
            f"  <!-- section {section_index} generation failed: {safe} -->\n"
            f'  <div class="error-placeholder"><p>このセクションの生成に失敗しました</p></div>\n'
            f"</section>"
        ),
        "css": (
            f".{ns} .error-placeholder {{ padding: 2rem; background: #f0f0f0; text-align: center; }}"
        ),
        "js": "",
    }


@dataclass
class JobContext:
    """Holds job information fetched once from the DB at the start of execution."""
    job_id: str
    input_folder: str
    output_dir: str
    model_type: str
    source_url: Optional[str] = None
    current_iteration: int = 0


@dataclass
class ImageContext:
    """Holds image metadata loaded once to avoid repeated Image.open() calls."""
    path: str
    width: int
    height: int
    is_full_page: bool


class ReplicatorRunner:
    """Site replication runner class"""

    def __init__(self, model_type: Optional[str] = None):
        """
        Args:
            model_type: Model to use ("claude" or "gemini").
                        If None, uses settings.IMAGE_GENERATOR_MODEL.
        """
        if model_type is None:
            model_type = settings.IMAGE_GENERATOR_MODEL
        self.model_type = model_type
        self.image_generator = create_image_generator(model_type)
        self.extractor = DesignExtractor()
        logger.info(f"Using image generator: {self.image_generator.get_model_name()}")

    async def run(self, job_id: str):
        """
        Execute a replication job.

        Args:
            job_id: Job ID
        """
        async with _semaphore:
            await self._execute(job_id)

    async def _execute(self, job_id: str):
        """Job execution body"""
        logger.info(f"Starting replication job: {job_id}")

        # task_013/task_010: reset the module-level usage counter at the start of
        # the job so the recorded usage/cost reflects this job only. The counter
        # is read at the end (success or failure) and appended to metrics_json.
        reset_usage_totals()

        try:
            # Fetch job info once from DB
            job = await get_replication_job(job_id)
            if job is None:
                raise ValueError(f"Job not found: {job_id}")

            job_ctx = JobContext(
                job_id=cast(str, job.id),
                input_folder=cast(str, job.input_folder),
                output_dir=cast(str, job.output_dir),
                model_type=cast(str, job.model_type or self.model_type),
                source_url=cast(Optional[str], job.source_url),
                current_iteration=cast(int, job.current_iteration),
            )

            # Phase 1: Image loading (instead of scraping)
            await self._update_status(job_id, ReplicationStatus.SCRAPING)
            image_path = await find_screenshot(job_id)
            html_content = await read_html_file(job_id)
            video_path = await find_video_file(job_id)

            # Load URL info (added in Phase 2)
            source_url = await read_url_file(job_id, image_path)

            # Design extraction
            logger.info("Extracting design tokens...")
            if html_content:
                design_tokens = self.extractor.extract_from_html(html_content)
            else:
                design_tokens = self.extractor.extract_from_image(image_path)
            logger.info(f"Design tokens: {design_tokens}")

            # task_007: PageSpec — build the ground-truth text/structure
            # inventory from source.html when available. None when there is
            # no HTML source (FireShot-only inputs keep prior behavior).
            page_spec: Optional[PageSpec] = build_page_spec(html_content) if html_content else None
            if page_spec:
                logger.info(f"PageSpec built: {len(page_spec.text_inventory)} text items")

            # Phase 2: Generation
            await self._update_status(job_id, ReplicationStatus.GENERATING)

            # Load image info once
            from PIL import Image
            img = await asyncio.to_thread(Image.open, image_path)
            width, height = img.size
            img.close()

            is_full_page = height > width * 2.5  # Slightly relaxed threshold

            img_ctx = ImageContext(
                path=image_path,
                width=width,
                height=height,
                is_full_page=is_full_page,
            )

            # task_008: structured analysis (image_regions) + real asset supply.
            # Analysis failures (API error, refusal, etc.) fall back to no
            # assets rather than failing the job — asset supply is a quality
            # improvement, not a hard dependency of generation.
            analysis: Optional[AnalysisResult] = await self._safe_analyze(img_ctx.path)
            assets: list[AssetItem] = []
            assets_block = ""
            output_dir_abs = os.path.abspath(job_ctx.output_dir)
            if analysis is not None:
                try:
                    assets = await build_assets(
                        job_id,
                        img_ctx.path,
                        analysis,
                        output_dir_abs,
                        page_spec=page_spec,
                        source_url=source_url,
                    )
                    assets_block = build_assets_manifest_block(assets)
                except Exception as e:
                    logger.warning(f"Asset build failed for job {job_id}, continuing without assets: {e}")

            generated_code = {}

            # task_009: deterministic section plan (used for both generation and
            # for the evaluation harness section boundaries). None on the
            # normal-size path (single-image generation, no sectioning).
            section_boundaries: Optional[list[int]] = None
            mask_regions: Optional[list[dict]] = None

            # Always generate from image (don't use HTML)
            if img_ctx.is_full_page:
                # task_009: plan sections from the structured analysis (falls
                # back to equal split when analysis is unavailable), then
                # generate each section as a namespaced fragment and assemble
                # deterministically.
                plans = plan_sections(
                    analysis,
                    img_ctx.height,
                    img_ctx.width,
                    page_spec=page_spec,
                    assets=assets,
                )
                logger.info(
                    f"Full page without HTML ({img_ctx.width}x{img_ctx.height}), "
                    f"planned {len(plans)} sections"
                )
                multi_gen = MultiSectionGenerator(self.image_generator, num_sections=len(plans))
                generated_code = await self._generate_multi_section(
                    multi_gen, img_ctx.path, job_id, plans,
                    design_tokens=design_tokens, page_spec=page_spec,
                )
                # Interior boundaries (drop 0 and image_height) for section-aligned
                # evaluation. mask_regions come from the analysis image regions so
                # generated assets (which never match the original pixel-for-pixel)
                # do not pollute the visual score.
                section_boundaries = [p.y_start for p in plans if p.y_start > 0]
                if analysis is not None and analysis.image_regions:
                    mask_regions = [
                        {"x": r.x, "y": r.y, "width": r.width, "height": r.height}
                        for r in analysis.image_regions
                    ]
            else:
                # Normal size + no HTML: generate from image only
                logger.info("Normal page size + No HTML source, generating from image only")
                generated_code = await self._generate_from_image(
                    img_ctx.path,
                    job_id,
                    html_content=None,
                    video_path=video_path,
                    design_tokens=design_tokens,
                    page_spec=page_spec,
                    assets_block=assets_block,
                    assets=assets,
                )

            # Initial save (use output_dir from job context)
            output_dir = await self._save_files(job_id, generated_code, output_dir=job_ctx.output_dir)
            logger.info(f"Initial files generated in: {output_dir}")

            # Evaluate the initial generation (ground truth for the ratchet).
            source_html_path = await find_source_html_path(job_id)
            initial_eval = await self._safe_evaluate(
                output_dir, img_ctx.path, source_html_path, stage="initial",
                section_boundaries=section_boundaries, mask_regions=mask_regions,
            )

            iterations: list[dict] = []
            if initial_eval is not None:
                iterations.append({"stage": "initial", "eval": initial_eval.to_dict()})

            # task_010: closed-loop verification (VERIFYING_1..3 + strict tool use
            # patches). Replaces the old full-regeneration refinement + ratchet.
            # Renders the current best, locates the weakest section, requests
            # local search/replace patches, re-evaluates, and adopts ONLY when
            # every section score and CFS are non-decreasing (ratchet).
            code = generated_code
            best_eval = initial_eval
            unmet_sections = await self._run_verify_loop(
                job_id=job_id,
                code=code,
                best_eval=best_eval,
                initial_eval=initial_eval,
                image_path=img_ctx.path,
                source_html_path=source_html_path,
                output_dir=job_ctx.output_dir,
                section_boundaries=section_boundaries,
                mask_regions=mask_regions,
                iterations=iterations,
            )
            # _run_verify_loop mutates `iterations` in place and persists adopted
            # code via _save_files; it returns (final_eval, unmet_section_indices).
            final_eval, unmet = unmet_sections

            # Persist metrics (evaluation history + usage/cost) for the job.
            metrics: dict = {}
            if final_eval is not None:
                metrics = {
                    "cfs": final_eval.cfs,
                    "final": final_eval.to_dict(),
                    "iterations": iterations,
                    "model_id": settings.GENERATOR_MODEL_ID,
                }
            elif iterations:
                # No measurable evaluation, but record whatever iteration history
                # exists so the run is auditable.
                metrics = {
                    "iterations": iterations,
                    "model_id": settings.GENERATOR_MODEL_ID,
                }
            self._attach_usage(metrics)
            if metrics:
                try:
                    await update_replication_metrics(job_id, metrics)
                except Exception as e:
                    logger.warning(f"Failed to persist replication metrics for job {job_id}: {e}")

            # Completion status. Section-level shortfall (verification did not
            # reach the threshold within MAX_VERIFY_ITERATIONS) and generation
            # failures both map to COMPLETED_WITH_WARNINGS.
            warning_parts: list[str] = []
            if '_metadata' in generated_code and generated_code['_metadata'].get('failed_sections'):
                failed = generated_code['_metadata']['failed_sections']
                warning_parts.append(f"一部のセクション生成に失敗しました: {failed}")
            if unmet:
                warning_parts.append(
                    f"検証で閾値未達のセクションがあります（{settings.MAX_VERIFY_ITERATIONS}周終了）: {unmet}"
                )

            if warning_parts:
                warning_msg = " / ".join(warning_parts)
                await self._update_status(
                    job_id, ReplicationStatus.COMPLETED_WITH_WARNINGS, warnings=warning_msg
                )
                logger.warning(f"Job {job_id}: {warning_msg}")
            else:
                await self._update_status(job_id, ReplicationStatus.COMPLETED)
                logger.info(f"Replication job completed: {job_id}")

        except ImageGenerationError as e:
            logger.error(f"Replication job failed: {job_id} - {e}")
            await self._update_status(job_id, ReplicationStatus.FAILED, str(e))
            await self._persist_usage_only(job_id)
        except Exception as e:
            logger.exception(f"Unexpected error in replication job: {job_id}")
            await self._update_status(job_id, ReplicationStatus.FAILED, str(e))
            await self._persist_usage_only(job_id)
        finally:
            cleanup_job(job_id)

    async def _reconstruct_from_html(
        self,
        image_path: str,
        html_content: str,
        video_path: Optional[str] = None,
        design_tokens: Optional[dict] = None
    ) -> dict:
        """
        Generate site from image + video (HTML as reference only).

        Simple approach: AI generates HTML/CSS/JS from the visual appearance.
        Does not depend on original HTML.

        Args:
            image_path: Screenshot image path
            html_content: Original HTML source (passed as reference, but generates mainly from image)
            video_path: Recording video path
            design_tokens: Design tokens

        Returns:
            {"html": "...", "css": "...", "js": "..."}
        """
        logger.info("Generating from image + video (HTML as reference only)")
        logger.info(f"  Image: {image_path}")
        logger.info(f"  Video: {video_path}")
        logger.info(f"  Design tokens: {bool(design_tokens)}")

        # Generate from image (don't pass HTML = AI generates freely)
        return await self.image_generator.generate_from_image(
            image_path,
            html_content=None,
            video_path=video_path,
            design_tokens=design_tokens
        )

    async def _generate_from_image(
        self,
        image_path: str,
        job_id: Optional[str] = None,
        html_content: Optional[str] = None,
        video_path: Optional[str] = None,
        design_tokens: Optional[dict] = None,
        page_spec: Optional[PageSpec] = None,
        assets_block: str = "",
        assets: Optional[list] = None,
    ) -> dict:
        """Generate code from image (multi-section for full pages)"""
        from PIL import Image

        # Check image size
        img = await asyncio.to_thread(Image.open, image_path)
        width, height = img.size
        img.close()

        # Full page (height > 3x width): multi-section generation
        if height > width * 3:
            # task_009: plan sections deterministically (no analysis available on
            # this secondary path -> equal-split fallback) and generate as
            # namespaced fragments.
            plans = plan_sections(
                None, height, width, page_spec=page_spec, assets=assets or [],
            )
            logger.info(
                f"Full page detected ({width}x{height}), planned {len(plans)} sections"
            )
            multi_gen = MultiSectionGenerator(self.image_generator, num_sections=len(plans))
            return await self._generate_multi_section(
                multi_gen, image_path, job_id, plans,
                design_tokens=design_tokens, page_spec=page_spec,
            )
        else:
            # Normal single generation. page_spec/assets_block are
            # Claude-generator-only kwargs (task_007/task_008, non-scope for
            # Gemini); only pass them to Claude (via ClaudeImageGenerator
            # directly) so the Gemini path (unchanged by this task) keeps
            # working through the same BaseImageGenerator.generate_from_image
            # signature.
            if (page_spec is not None or assets_block) and self.model_type == "claude":
                from app.services.replicator.claude_image_generator import (
                    ClaudeImageGenerator,
                )
                assert isinstance(self.image_generator, ClaudeImageGenerator)
                return await self.image_generator.generate_from_image(
                    image_path,
                    html_content=html_content,
                    video_path=video_path,
                    design_tokens=design_tokens,
                    page_spec=page_spec,
                    assets_block=assets_block,
                )
            return await self.image_generator.generate_from_image(
                image_path,
                html_content=html_content,
                video_path=video_path,
                design_tokens=design_tokens,
            )

    async def _generate_multi_section(
        self,
        multi_gen: MultiSectionGenerator,
        image_path: str,
        job_id: Optional[str],
        plans: list[SectionPlan],
        *,
        design_tokens: Optional[dict] = None,
        page_spec: Optional[PageSpec] = None,
    ) -> dict:
        """Multi-section generation (task_009: namespaced fragments + deterministic
        assembler).

        Each SectionPlan is cropped from the full-page image, generated as an
        HTML fragment (root <section class="sec-{i}">), CSS-scoped/JS-wrapped via
        section_pipeline, and assembled deterministically. Per-section retry and
        the failed-section metadata (used to emit COMPLETED_WITH_WARNINGS) are
        preserved from the previous pipeline.
        """
        from PIL import Image

        from app.services.replicator.base_image_generator import ImageGenerationError
        from app.services.replicator.multi_section_generator import crop_section

        logger.info("Full page detected - using multi-section generation (namespaced)")

        def _load_and_convert_image(path):
            _img = Image.open(path)
            return self.image_generator._to_rgb(_img)

        img = await asyncio.to_thread(_load_and_convert_image, image_path)
        logger.info(f"Full page image size: {img.size}")

        # task_009: deterministic design tokens (:root) referenced by all
        # sections, plus the variable-name list surfaced to each section prompt.
        palette = None
        if page_spec is None:
            # Fall back to analysis palette when there is no HTML ground truth.
            # (analysis is not threaded here; build_tokens_css handles None.)
            palette = None
        tokens_css = build_tokens_css(page_spec, palette)
        token_vars = ", ".join(token_var_names(tokens_css))

        if design_tokens:
            design_colors = ", ".join(design_tokens.get("colors", []))
            design_fonts = ", ".join(design_tokens.get("fonts", []))
        else:
            design_colors = "(画像から推測)"
            design_fonts = "(画像から推測)"

        page_spec_block = page_spec.to_prompt_block() if page_spec else ""
        total = len(plans)

        scoped_results: list[dict] = []
        failed_sections: list[int] = []
        section_metadata: list[dict] = []

        for plan in plans:
            section_number = plan.index + 1
            start_time = time.time()
            section_img = crop_section(img, plan)
            section_assets_block = build_assets_manifest_block(plan.assets)

            base_prompt = multi_gen._build_section_prompt(
                plan,
                total,
                design_colors=design_colors,
                design_fonts=design_fonts,
                page_spec_block=page_spec_block,
                assets_block=section_assets_block,
                token_vars=token_vars,
            )

            try:
                logger.info(f"Generating section {section_number}/{total}...")

                result = await multi_gen._generate_section(
                    section_img,
                    base_prompt,
                    section_number=section_number,
                    max_retries=settings.MAX_RETRIES,
                    retry_delay_base=settings.RETRY_BACKOFF_BASE,
                )
                scoped, warnings = scope_section_result(result, plan.index)

                # task_009: if the CSS validator had to drop a rule (a selector it
                # could not scope), regenerate this section ONCE with the
                # violation appended to the prompt, and keep whichever result is
                # cleaner.
                if any("dropped rule" in w for w in warnings):
                    logger.warning(
                        f"Section {section_number}: CSS validator dropped rule(s) "
                        f"{warnings}; regenerating once"
                    )
                    retry_prompt = base_prompt + _css_violation_note(plan.index, warnings)
                    try:
                        retry_result = await multi_gen._generate_section(
                            section_img,
                            retry_prompt,
                            section_number=section_number,
                            max_retries=settings.MAX_RETRIES,
                            retry_delay_base=settings.RETRY_BACKOFF_BASE,
                        )
                        retry_scoped, retry_warnings = scope_section_result(
                            retry_result, plan.index
                        )
                        if not any("dropped rule" in w for w in retry_warnings):
                            scoped = retry_scoped
                    except ImageGenerationError as retry_err:
                        logger.warning(
                            f"Section {section_number}: CSS-violation regeneration "
                            f"failed, keeping first result: {retry_err}"
                        )

                scoped_results.append(scoped)

                elapsed = time.time() - start_time
                section_metadata.append({
                    'section': section_number,
                    'status': 'success',
                    'time': elapsed,
                    'html_length': len(scoped.get('html', '')),
                })

                if plan.index < total - 1:
                    await asyncio.sleep(1.5)

            except ImageGenerationError as e:
                elapsed = time.time() - start_time
                logger.error(
                    f"Failed to generate section {section_number} after all retries: {e}",
                    exc_info=True,
                )
                failed_sections.append(section_number)
                section_metadata.append({
                    'section': section_number,
                    'status': 'failed',
                    'time': elapsed,
                    'error': str(e),
                })
                if plan.index == 0:
                    logger.error("First section failed - cannot continue")
                    raise ImageGenerationError(
                        "Critical: First section failed to generate. Cannot create valid HTML document."
                    )
                # Namespaced error placeholder (already scoped: selector under .sec-N).
                scoped_results.append(_failed_section_placeholder(plan.index, str(e)))

            except Exception as e:
                elapsed = time.time() - start_time
                logger.exception(f"Unexpected error in section {section_number}: {e}")
                failed_sections.append(section_number)
                section_metadata.append({
                    'section': section_number,
                    'status': 'error',
                    'time': elapsed,
                    'error': str(e),
                })
                if plan.index == 0:
                    raise ImageGenerationError(f"Critical: First section failed unexpectedly: {e}")
                scoped_results.append(_failed_section_placeholder(plan.index, str(e)[:100]))

        logger.info(
            f"Section generation completed: {len(scoped_results)} sections, "
            f"{len(failed_sections)} failed"
        )

        if not scoped_results:
            raise ImageGenerationError("All sections failed to generate")
        if len(failed_sections) == total:
            raise ImageGenerationError("All sections failed to generate")
        if failed_sections:
            logger.warning(f"Partial generation: Failed sections = {failed_sections}")

        # task_009: deterministic assembly (no string-concat merge / regex tag repair).
        page_title = _page_title_from_page_spec(page_spec)
        merged = assemble(scoped_results, tokens_css, page_title)

        merged['_metadata'] = {
            'total_sections': total,
            'successful_sections': total - len(failed_sections),
            'failed_sections': failed_sections,
            'section_details': section_metadata,
        }

        return merged

    async def _safe_analyze(self, image_path: str) -> Optional[AnalysisResult]:
        """Run structured screenshot analysis (task_003/task_008), swallowing failures.

        Analysis is only supported through the Claude generator's vision
        endpoint (image_regions detection is not implemented for the Gemini
        path — non-scope for this task). Any failure (missing API key,
        refusal, non-Claude generator, encoding error) results in None so
        that asset supply degrades to "no assets" rather than failing the
        job — asset supply is a quality improvement, not a hard dependency.
        """
        try:
            from app.services.replicator.claude_image_generator import (
                ClaudeImageGenerator,
            )

            if not isinstance(self.image_generator, ClaudeImageGenerator):
                logger.info(
                    "Structured analysis skipped: image_generator is not Claude (%s)",
                    self.model_type,
                )
                return None

            img, _ = self.image_generator._prepare_image(image_path)
            image_data, media_type = self.image_generator._encode_image_to_base64(img)
            image_type = "png" if media_type.endswith("png") else "jpeg"

            return await analyze_screenshot_structured(
                self.image_generator, image_path, image_data, image_type
            )
        except Exception as e:  # noqa: BLE001 - analysis is best-effort
            logger.warning(f"Structured analysis failed for {image_path}: {e}")
            return None

    async def _safe_evaluate(
        self,
        generated_dir: str,
        target_screenshot_path: str,
        source_html_path: Optional[str],
        *,
        stage: str,
        section_boundaries: Optional[list[int]] = None,
        mask_regions: Optional[list[dict]] = None,
    ) -> Optional[EvalResult]:
        """Run the evaluation harness, swallowing failures.

        task_009: section_boundaries (the SectionPlan y edges) and mask_regions
        (analysis image regions) are forwarded to evaluate() so the section-
        aligned visual score matches the actual split and generated assets do
        not pollute it. Both default to None (equal-split, no masking) so the
        normal-size path and legacy callers behave as before.

        If evaluate() raises (e.g. Playwright/chromium unavailable), this logs a
        warning and returns None rather than propagating — an unmeasurable
        generation is treated conservatively (no ratchet comparison possible)
        but the job itself keeps running.
        """
        try:
            return await evaluate(
                generated_dir,
                target_screenshot_path,
                source_html_path,
                section_boundaries=section_boundaries,
                mask_regions=mask_regions,
            )
        except Exception as e:
            logger.warning(f"Evaluation failed at stage='{stage}' for dir={generated_dir}: {e}")
            return None

    # ------------------------------------------------------------------
    # task_010: closed-loop verification (VERIFYING_1..3 + patches)
    # ------------------------------------------------------------------

    async def _run_verify_loop(
        self,
        *,
        job_id: str,
        code: dict,
        best_eval: Optional[EvalResult],
        initial_eval: Optional[EvalResult],
        image_path: str,
        source_html_path: Optional[str],
        output_dir: str,
        section_boundaries: Optional[list[int]],
        mask_regions: Optional[list[dict]],
        iterations: list[dict],
    ) -> tuple[Optional[EvalResult], list[int]]:
        """Run up to settings.MAX_VERIFY_ITERATIONS verification rounds.

        Each round: transition to VERIFYING_{iteration}, check the pass
        condition, else locate the weakest section, request local patches
        (strict tool use), apply them, re-evaluate, and adopt ONLY when the
        candidate does not regress any section score or CFS (ratchet). Adopted
        code is persisted to output_dir via _save_files.

        Mutates `iterations` in place (appends one record per round). Returns
        (final_eval, unmet_section_indices) where unmet is the list of section
        indices still below settings.VERIFY_SECTION_THRESHOLD after the loop
        (empty when the pass condition was met, or when evaluation was never
        possible).
        """
        # Patches are only available through the Claude generator's tool use.
        from app.services.replicator.claude_image_generator import ClaudeImageGenerator

        max_iters = settings.MAX_VERIFY_ITERATIONS
        for iteration in range(1, max_iters + 1):
            status = getattr(ReplicationStatus, f"VERIFYING_{iteration}", None)
            if status is not None:
                await self._update_status(job_id, status)

            if best_eval is None:
                # No measurable baseline: cannot locate a defect or ratchet.
                logger.info("Verify loop: no evaluation available; stopping.")
                return None, []

            # Pass condition: every section >= threshold AND cfs >= threshold.
            if self._verify_passed(best_eval):
                logger.info(
                    "Verify loop: pass condition met at iteration %d (cfs=%.2f)",
                    iteration, best_eval.cfs,
                )
                return best_eval, []

            target_index = self._weakest_section_index(best_eval)
            if target_index is None:
                logger.info("Verify loop: no section scores to target; stopping.")
                return best_eval, self._unmet_sections(best_eval)

            record: dict = {
                "stage": f"verify_{iteration}",
                "target_section": target_index,
                "patches_submitted": 0,
                "patches_applied": 0,
                "patches_rejected": 0,
                "adopted": False,
                "eval": None,
                "reason": "",
            }

            if not isinstance(self.image_generator, ClaudeImageGenerator):
                record["reason"] = "patches unavailable: generator is not Claude"
                iterations.append(record)
                logger.info(record["reason"] + "; stopping verify loop.")
                return best_eval, self._unmet_sections(best_eval)
            claude_gen = self.image_generator

            # Build the target/rendered tile pair for the weakest section band.
            try:
                target_tile_b64, rendered_tile_b64 = await self._build_verify_tiles(
                    code=code,
                    image_path=image_path,
                    best_eval=best_eval,
                    section_boundaries=section_boundaries,
                    target_index=target_index,
                    assets_source_dir=output_dir,
                )
            except Exception as e:  # noqa: BLE001 - tile prep is best-effort
                record["reason"] = f"tile preparation failed: {e}"
                iterations.append(record)
                logger.warning(record["reason"] + "; stopping verify loop.")
                return best_eval, self._unmet_sections(best_eval)

            ns = f"sec-{target_index}"
            section_code = _extract_section_fragment(code, target_index)
            defect_summary = self._defect_summary(best_eval, target_index)

            try:
                patches = await request_patches(
                    claude_gen,
                    target_tile_b64=target_tile_b64,
                    rendered_tile_b64=rendered_tile_b64,
                    section_code=section_code,
                    defect_summary=defect_summary,
                    ns=ns,
                )
            except Exception as e:  # noqa: BLE001 - request failures stop the loop
                record["reason"] = f"patch request failed: {e}"
                iterations.append(record)
                logger.warning(record["reason"] + "; stopping verify loop.")
                return best_eval, self._unmet_sections(best_eval)

            record["patches_submitted"] = len(patches)
            candidate, patch_records = apply_patches(code, patches, ns)
            applied = [r for r in patch_records if r.get("applied")]
            record["patches_applied"] = len(applied)
            record["patches_rejected"] = len(patch_records) - len(applied)
            record["patch_records"] = patch_records

            if not applied:
                record["reason"] = "no patches applied (all rejected or none submitted)"
                iterations.append(record)
                logger.info(record["reason"] + "; stopping verify loop.")
                return best_eval, self._unmet_sections(best_eval)

            # Evaluate the candidate in an isolated temp dir with the SAME
            # boundaries/mask so the ratchet compares like with like.
            cand_eval = await self._evaluate_candidate(
                candidate, image_path, source_html_path,
                section_boundaries=section_boundaries, mask_regions=mask_regions,
                stage=f"verify_{iteration}",
                assets_source_dir=output_dir,
            )
            if cand_eval is not None:
                record["eval"] = cand_eval.to_dict()

            if cand_eval is None:
                record["reason"] = "candidate evaluation failed; unmeasurable changes not adopted"
                iterations.append(record)
                logger.info(record["reason"] + "; stopping verify loop.")
                return best_eval, self._unmet_sections(best_eval)

            # Absolute floor = the initial generation's scores (drift-proof).
            # best_eval is non-None here, and best_eval == initial_eval on the
            # first round; fall back to best_eval if initial was unavailable.
            floor_eval = initial_eval if initial_eval is not None else best_eval
            adopted = _ratchet_ok(best_eval, cand_eval, floor_eval)
            record["adopted"] = adopted
            if adopted:
                record["reason"] = (
                    f"adopted: cfs +{cand_eval.cfs - best_eval.cfs:.2f} "
                    f"(>= margin {settings.RATCHET_CFS_ADOPT_MARGIN}) and all sections within "
                    f"{settings.RATCHET_SECTION_TOLERANCE}pt of initial floor"
                )
                code = candidate
                best_eval = cand_eval
                await self._save_files(job_id, code, output_dir=output_dir)
                logger.info(
                    "Verify loop iteration %d: patch adopted (cfs=%.2f)",
                    iteration, best_eval.cfs,
                )
            else:
                # Ratchet rejection: keep `best` and keep trying in later rounds
                # (the loop does NOT stop on a mere regression — it stops only on
                # no-applicable-patch or unmeasurable-candidate).
                record["reason"] = (
                    f"rejected by ratchet (best_cfs={best_eval.cfs}, cand_cfs={cand_eval.cfs}, "
                    f"margin={settings.RATCHET_CFS_ADOPT_MARGIN}, tolerance={settings.RATCHET_SECTION_TOLERANCE}, "
                    f"initial_sections={floor_eval.visual_sections}, "
                    f"cand_sections={cand_eval.visual_sections})"
                )
                logger.info(
                    "Verify loop iteration %d: patch discarded by ratchet (best kept).",
                    iteration,
                )
            iterations.append(record)
            # Continue to the next iteration regardless of adoption.

        # Exhausted all iterations without meeting the pass condition.
        return best_eval, self._unmet_sections(best_eval)

    def _verify_passed(self, ev: EvalResult) -> bool:
        """Pass condition: every section score >= VERIFY_SECTION_THRESHOLD and
        cfs >= VERIFY_CFS_THRESHOLD."""
        sections_ok = bool(ev.visual_sections) and all(
            s >= settings.VERIFY_SECTION_THRESHOLD for s in ev.visual_sections
        )
        cfs_ok = ev.cfs >= settings.VERIFY_CFS_THRESHOLD
        return sections_ok and cfs_ok

    def _unmet_sections(self, ev: Optional[EvalResult]) -> list[int]:
        """Indices of sections still below VERIFY_SECTION_THRESHOLD."""
        if ev is None or not ev.visual_sections:
            return []
        return [
            i
            for i, s in enumerate(ev.visual_sections)
            if s < settings.VERIFY_SECTION_THRESHOLD
        ]

    @staticmethod
    def _weakest_section_index(ev: EvalResult) -> Optional[int]:
        """Index of the lowest-scoring section (ties -> lowest index)."""
        if not ev.visual_sections:
            return None
        best_i = 0
        best_v = ev.visual_sections[0]
        for i, v in enumerate(ev.visual_sections):
            if v < best_v:
                best_v = v
                best_i = i
        return best_i

    @staticmethod
    def _defect_summary(ev: EvalResult, target_index: int) -> str:
        """Human-readable defect description passed into the patch prompt."""
        try:
            score = ev.visual_sections[target_index]
        except IndexError:
            score = float("nan")
        return (
            f"セクション {target_index}（.sec-{target_index}）の視覚類似度が "
            f"{score:.1f}% と最も低く、目標に対して劣化しています。"
            f"全体 CFS={ev.cfs:.1f}、セクション別スコア={ev.visual_sections}。"
            f"2枚の画像の差異（レイアウト・色・余白・テキスト位置など）を埋めてください。"
        )

    async def _build_verify_tiles(
        self,
        *,
        code: dict,
        image_path: str,
        best_eval: EvalResult,
        section_boundaries: Optional[list[int]],
        target_index: int,
        assets_source_dir: Optional[str] = None,
    ) -> tuple[str, str]:
        """Build (target_tile_b64, rendered_tile_b64) for the target section band.

        The target tile is cropped from the original screenshot (image_path).
        The rendered tile is produced by rendering the current best code, then
        resizing to the target width and cropping the SAME y band (matching how
        evaluate() aligns generated vs target coordinates).

        assets_source_dir: the job's output dir whose assets/ is materialized
        into the render temp dir so the "current" tile shows real images
        instead of 404 placeholders.
        """
        import base64
        import io

        from PIL import Image

        def _target_edges(tgt_h: int) -> list[int]:
            if section_boundaries:
                bounds = sorted({b for b in section_boundaries if 0 < b < tgt_h})
                return [0, *bounds, tgt_h]
            n = max(1, settings.EVAL_SECTION_COUNT)
            return [round(tgt_h * i / n) for i in range(n + 1)]

        # 1) Target tile from the original screenshot.
        def _crop_target() -> bytes:
            with Image.open(image_path) as im:
                tgt = im.convert("RGB")
                edges = _target_edges(tgt.height)
                i = min(target_index, len(edges) - 2)
                y0, y1 = edges[i], edges[i + 1]
                crop = tgt.crop((0, y0, tgt.width, max(y0 + 1, y1)))
                buf = io.BytesIO()
                crop.save(buf, format="PNG")
                return buf.getvalue()

        target_bytes = await asyncio.to_thread(_crop_target)

        # 2) Rendered tile: render best code, resize to target width, crop band.
        rendered_bytes = await self._render_and_crop_band(
            code, image_path, section_boundaries, target_index,
            assets_source_dir=assets_source_dir,
        )

        target_b64 = base64.standard_b64encode(target_bytes).decode("utf-8")
        rendered_b64 = base64.standard_b64encode(rendered_bytes).decode("utf-8")
        return target_b64, rendered_b64

    async def _render_and_crop_band(
        self,
        code: dict,
        image_path: str,
        section_boundaries: Optional[list[int]],
        target_index: int,
        *,
        assets_source_dir: Optional[str] = None,
    ) -> bytes:
        """Render `code`, align to the target screenshot's width, and crop the
        target section's y band. Returns PNG bytes.

        The temp dir is materialized with the job's assets/ (see
        materialize_code_dir) so relative asset references resolve during
        rendering exactly as they do in the real output_dir.
        """
        import io

        from PIL import Image

        temp_dir = await asyncio.to_thread(
            materialize_code_dir, code, "verify_render_", assets_source_dir
        )
        try:
            rendered_png = await render_page(temp_dir, settings.EVAL_VIEWPORT_WIDTH)

            def _align_and_crop() -> bytes:
                gen = Image.open(io.BytesIO(rendered_png)).convert("RGB")
                with Image.open(image_path) as im:
                    tgt = im.convert("RGB")
                    tgt_w, tgt_h = tgt.width, tgt.height
                # Resize gen to target width (as evaluate() does).
                if gen.width != tgt_w and gen.width > 0:
                    new_h = max(1, round(gen.height * tgt_w / gen.width))
                    gen = gen.resize((tgt_w, new_h), Image.Resampling.LANCZOS)
                if section_boundaries:
                    bounds = sorted({b for b in section_boundaries if 0 < b < tgt_h})
                    edges = [0, *bounds, tgt_h]
                else:
                    n = max(1, settings.EVAL_SECTION_COUNT)
                    edges = [round(tgt_h * i / n) for i in range(n + 1)]
                i = min(target_index, len(edges) - 2)
                y0, y1 = edges[i], edges[i + 1]
                # Clamp the band to the rendered image height (it may be shorter).
                g0 = min(y0, gen.height)
                g1 = min(max(y0 + 1, y1), gen.height)
                if g1 <= g0:
                    g0 = max(0, gen.height - 1)
                    g1 = gen.height
                crop = gen.crop((0, g0, gen.width, g1))
                buf = io.BytesIO()
                crop.save(buf, format="PNG")
                return buf.getvalue()

            return await asyncio.to_thread(_align_and_crop)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _evaluate_candidate(
        self,
        candidate: dict,
        target_screenshot_path: str,
        source_html_path: Optional[str],
        *,
        section_boundaries: Optional[list[int]],
        mask_regions: Optional[list[dict]],
        stage: str,
        assets_source_dir: Optional[str] = None,
    ) -> Optional[EvalResult]:
        """Materialize a candidate code dict (with the job's assets/) into a
        temp dir and evaluate it, so the candidate scores on equal footing with
        the output_dir evaluation of `best` (asset parity)."""
        temp_dir = await asyncio.to_thread(
            materialize_code_dir, candidate, "verify_eval_", assets_source_dir
        )
        try:
            return await self._safe_evaluate(
                temp_dir, target_screenshot_path, source_html_path, stage=stage,
                section_boundaries=section_boundaries, mask_regions=mask_regions,
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _attach_usage(self, metrics: dict) -> None:
        """Attach the module-level usage totals + estimated cost to a metrics dict."""
        totals = get_usage_totals()
        metrics["usage"] = {
            "input_tokens": totals.input_tokens,
            "output_tokens": totals.output_tokens,
            "cache_creation_input_tokens": totals.cache_creation_input_tokens,
            "cache_read_input_tokens": totals.cache_read_input_tokens,
            "call_count": totals.call_count,
        }
        metrics["estimated_cost_usd"] = estimate_cost_usd(totals)

    async def _persist_usage_only(self, job_id: str) -> None:
        """On failure, still record usage/cost into metrics_json (merging with
        any existing metrics so prior iteration history is preserved)."""
        try:
            job = await get_replication_job(job_id)
            metrics: dict = {}
            if job is not None and job.metrics_json:
                import json
                try:
                    metrics = json.loads(str(job.metrics_json))
                except (json.JSONDecodeError, TypeError):
                    metrics = {}
            self._attach_usage(metrics)
            await update_replication_metrics(job_id, metrics)
        except Exception as e:  # noqa: BLE001 - metrics persistence is best-effort
            logger.warning(f"Failed to persist usage metrics for failed job {job_id}: {e}")

    async def _save_files(self, job_id: str, code: dict, output_dir: Optional[str] = None) -> str:
        """
        Save generated files.

        Args:
            job_id: Job ID
            code: Generated code dict with html/css/js keys
            output_dir: Output directory path. If None, fetches from DB.

        Returns:
            Output directory path
        """
        if output_dir is None:
            job = await get_replication_job(job_id)
            # get_replication_job returns Optional[ReplicationJobModel]; this call
            # site has always assumed job_id refers to an existing job (same
            # assumption as other DB helper call sites in this module, e.g.
            # _execute's job fetch). cast narrows Optional[str] -> str without
            # adding a new runtime branch/behavior change (a nonexistent job_id
            # still fails at attribute access on job, as before).
            output_dir_name = cast(str, job.output_dir)  # type: ignore[union-attr]
        else:
            output_dir_name = output_dir

        # Create output directory
        output_dir_abs = os.path.abspath(output_dir_name)
        os.makedirs(output_dir_abs, exist_ok=True)

        # Save files
        html_path = os.path.join(output_dir_abs, "index.html")
        css_path = os.path.join(output_dir_abs, "styles.css")
        js_path = os.path.join(output_dir_abs, "script.js")

        # Add CSS/JS links to HTML (if needed)
        html_content = code.get("html", "")

        # Normalize paths (./styles.css -> styles.css)
        html_content = html_content.replace('href="./styles.css"', 'href="styles.css"')
        html_content = html_content.replace("href='./styles.css'", "href='styles.css'")
        html_content = html_content.replace('src="./script.js"', 'src="script.js"')
        html_content = html_content.replace("src='./script.js'", "src='script.js'")

        # Unify style.css -> styles.css (AI sometimes generates style.css)
        html_content = html_content.replace('href="style.css"', 'href="styles.css"')
        html_content = html_content.replace("href='style.css'", "href='styles.css'")

        # Add CSS link only if not already present
        has_css_link = 'href="styles.css"' in html_content or "href='styles.css'" in html_content
        if not has_css_link and code.get("css"):
            if '</head>' in html_content:
                html_content = html_content.replace(
                    "</head>",
                    '  <link rel="stylesheet" href="styles.css">\n</head>'
                )
            elif '</HEAD>' in html_content:
                html_content = html_content.replace(
                    "</HEAD>",
                    '  <link rel="stylesheet" href="styles.css">\n</HEAD>'
                )

        # Add JS link only if not already present
        has_js_link = 'src="script.js"' in html_content or "src='script.js'" in html_content
        if not has_js_link and code.get("js"):
            if '</body>' in html_content:
                html_content = html_content.replace(
                    "</body>",
                    '  <script src="script.js"></script>\n</body>'
                )
            elif '</BODY>' in html_content:
                html_content = html_content.replace(
                    "</BODY>",
                    '  <script src="script.js"></script>\n</BODY>'
                )

        # Debug log
        logger.info(f"Saving files - code dict keys: {list(code.keys())}")
        logger.info(f"HTML length: {len(html_content)}, CSS length: {len(code.get('css', ''))}, JS length: {len(code.get('js', ''))}")

        async with aiofiles.open(html_path, 'w', encoding='utf-8') as f:
            await f.write(html_content)

        async with aiofiles.open(css_path, 'w', encoding='utf-8') as f:
            await f.write(code.get("css", ""))

        async with aiofiles.open(js_path, 'w', encoding='utf-8') as f:
            await f.write(code.get("js", ""))

        # DB update via db_helpers
        await update_replication_files(
            job_id,
            html_filename="index.html",
            css_filename="styles.css",
            js_filename="script.js",
        )

        logger.info(f"Files saved to: {output_dir_abs}")
        return output_dir_abs

    async def _update_status(
        self,
        job_id: str,
        status: ReplicationStatus,
        error_message: Optional[str] = None,
        warnings: Optional[str] = None
    ):
        """Update status via db_helpers"""
        # Derive current_iteration from verifying_N statuses
        current_iteration = None
        if status.value.startswith("verifying_"):
            current_iteration = int(status.value.split("_")[1])

        await update_replication_status(
            job_id,
            status,
            current_iteration=current_iteration,
            error_message=error_message,
            warnings=warnings,
        )

        logger.info(f"Job {job_id} status: {status.value}")

    async def post_generation_url_refinement(self, job_id: str) -> bool:
        """
        Post-generation refinement step using URL information.

        Delegates to replicator.refinement module.

        Args:
            job_id: Job ID

        Returns:
            True if refinement succeeded, False otherwise
        """
        return await _post_generation_url_refinement(
            self.image_generator,
            job_id,
            find_screenshot,
            read_url_file,
        )
