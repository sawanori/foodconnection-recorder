"""
Code refinement module.

Handles the post-generation URL brush-up (post_generation_url_refinement).

task_010: the old full-regeneration path (and its refinement_prompt.j2 template)
was removed. The main generation loop now uses the strict-tool-use patch loop in
replicator_runner (patcher.py). Brush-up (post_generation_url_refinement) remains
here and keeps its evaluation-based ratchet; task_011 rewrites it to use real DOM.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from typing import Optional

import aiofiles
from sqlalchemy import select

from app.config import settings
from app.database import get_session
from app.db_helpers import get_replication_job, update_replication_metrics
from app.models import ReplicationJobModel
from app.services.replicator.evaluation import evaluate

logger = logging.getLogger(__name__)


def _brushup_ratchet_ok(before, after) -> bool:
    """task_010/task_011 tolerance-band ratchet for the single-shot brush-up.

    Adopt only if:
      - before/after have the same section count (else reject);
      - after.cfs >= before.cfs + settings.RATCHET_CFS_ADOPT_MARGIN (meaningful
        net gain, not measurement noise);
      - every section i: after[i] >= before[i] - settings.RATCHET_SECTION_TOLERANCE
        (no section drops more than the noise floor below the pre-brush-up
        scores — anti-mole-whacking guarantee).

    Brush-up is a single step, so the floor is `before` (== initial for this
    operation); there is no cumulative drift to guard against here.
    """
    if len(before.visual_sections) != len(after.visual_sections):
        return False
    if after.cfs < before.cfs + settings.RATCHET_CFS_ADOPT_MARGIN:
        return False
    tolerance = settings.RATCHET_SECTION_TOLERANCE
    return all(
        a >= b - tolerance
        for b, a in zip(before.visual_sections, after.visual_sections)
    )


async def post_generation_url_refinement(
    image_generator,
    job_id: str,
    find_screenshot_fn,
    read_url_file_fn,
) -> bool:
    """Post-generation brush-up using the REAL live page as ground truth (task_011).

    Flow:
      1. Resolve source_url (from the URL sidecar file).
      2. If a URL is available, fetch the live page (SiteScraper.capture_page):
         its full-page screenshot becomes the brush-up TARGET (real DOM/state),
         replacing the stored FireShot capture.
      3. Run ONE round of the task_010 strict-tool-use patch loop against that
         target (weakest `.sec-N` -> target/rendered tile pair -> apply_patches
         -> re-evaluate -> tolerance-band ratchet). Only a non-regressive,
         meaningful improvement is written back to output_dir.
      4. On any scrape failure (offline, load error), fall back to the stored
         screenshot as the target and run the same patch loop.

    The old "send the URL string in a prompt and regenerate the whole file"
    path is gone.

    Args:
        image_generator: Image generator instance (must be a ClaudeImageGenerator
            for patches; a non-Claude generator makes this a no-op returning False).
        job_id: Job ID.
        find_screenshot_fn: async (job_id) -> stored screenshot path.
        read_url_file_fn: async (job_id, screenshot_path) -> source URL or None.

    Returns:
        True if a brush-up patch was adopted, False otherwise.
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        output_dir = str(job.output_dir)

    stored_screenshot: Optional[str] = None
    source_url: Optional[str] = None
    try:
        stored_screenshot = await find_screenshot_fn(job_id)
        source_url = await read_url_file_fn(job_id, stored_screenshot)
    except Exception as e:  # noqa: BLE001 - URL/screenshot resolution is best-effort
        logger.warning(f"Failed to read URL/screenshot info: {e}")

    # Patches require the Claude generator's strict tool use.
    from app.services.replicator.claude_image_generator import ClaudeImageGenerator

    if not isinstance(image_generator, ClaudeImageGenerator):
        logger.info("Brush-up skipped: image generator is not Claude (patches unavailable).")
        return False

    # 1) Try to obtain a LIVE target screenshot from the source URL.
    live_target: Optional[str] = None
    live_tempdir: Optional[str] = None
    if source_url:
        from app.services.replicator.site_scraper import SiteScraper

        live_tempdir = tempfile.mkdtemp(prefix="brushup_live_")
        live_shot = os.path.join(live_tempdir, "live_target.png")
        try:
            await SiteScraper().capture_page(source_url, live_shot)
            live_target = live_shot
            logger.info(f"Brush-up target = live page screenshot ({source_url})")
        except Exception as e:  # noqa: BLE001 - ScrapingError or other -> fall back to stored shot
            logger.warning(
                f"Live page capture failed ({e}); falling back to stored screenshot."
            )
            shutil.rmtree(live_tempdir, ignore_errors=True)
            live_tempdir = None

    target_screenshot = live_target or stored_screenshot
    if not target_screenshot:
        logger.info("No brush-up target screenshot available; skipping.")
        if live_tempdir:
            shutil.rmtree(live_tempdir, ignore_errors=True)
        return False

    try:
        return await _run_brushup_patch_loop(
            image_generator=image_generator,
            job_id=job_id,
            output_dir=output_dir,
            target_screenshot=target_screenshot,
            used_live_target=bool(live_target),
        )
    except Exception as e:  # noqa: BLE001 - brush-up must never crash the caller
        logger.error(f"Brush-up patch loop failed: {e}")
        return False
    finally:
        if live_tempdir:
            shutil.rmtree(live_tempdir, ignore_errors=True)


async def _run_brushup_patch_loop(
    *,
    image_generator,
    job_id: str,
    output_dir: str,
    target_screenshot: str,
    used_live_target: bool,
) -> bool:
    """One round of the task_010 patch loop for brush-up against a supplied
    target screenshot. Reuses request_patches / apply_patches / fragment
    extraction / materialize_code_dir / evaluate from the main pipeline.

    Section handling: the generated code is a stack of `<section class="sec-N">`
    blocks. Sections are treated as equal vertical bands of the target (K bands
    for K sections), so the weakest evaluation band index maps directly to a
    real `.sec-N` for fragment extraction and patching.
    """
    import base64
    import io

    from PIL import Image

    from app.services.replicator.file_resolver import find_source_html_path
    from app.services.replicator.patcher import apply_patches, request_patches
    from app.services.replicator_runner import (
        _extract_section_fragment,
        materialize_code_dir,
    )

    html_file = os.path.join(output_dir, "index.html")
    css_file = os.path.join(output_dir, "styles.css")
    js_file = os.path.join(output_dir, "script.js")

    async with aiofiles.open(html_file, encoding="utf-8") as f:
        html_content = await f.read()
    async with aiofiles.open(css_file, encoding="utf-8") as f:
        css_content = await f.read()
    async with aiofiles.open(js_file, encoding="utf-8") as f:
        js_content = await f.read()
    code = {"html": html_content, "css": css_content, "js": js_content}

    # K = number of real .sec-N sections. Build K equal bands over the target so
    # the weakest band index == the section index to patch.
    section_count = len(re.findall(r'class\s*=\s*["\'][^"\']*\bsec-(\d+)\b', html_content))
    if section_count <= 0:
        logger.info("Brush-up: no .sec-N sections found in generated HTML; skipping.")
        return False

    def _target_size(path: str) -> tuple[int, int]:
        with Image.open(path) as im:
            return im.width, im.height

    tgt_w, tgt_h = await asyncio.to_thread(_target_size, target_screenshot)
    section_boundaries = [round(tgt_h * i / section_count) for i in range(1, section_count)]

    source_html_path = await find_source_html_path(job_id)

    # Baseline: evaluate output_dir (which has assets) against the target.
    try:
        before_eval = await evaluate(
            output_dir, target_screenshot, source_html_path,
            section_boundaries=section_boundaries,
        )
    except Exception as e:  # noqa: BLE001 - unmeasurable baseline -> nothing to do
        logger.warning(f"Brush-up: baseline evaluation failed ({e}); skipping.")
        return False

    # Weakest section band (ties -> lowest index).
    if not before_eval.visual_sections:
        logger.info("Brush-up: no section scores; skipping.")
        return False
    target_index = min(
        range(len(before_eval.visual_sections)),
        key=lambda i: before_eval.visual_sections[i],
    )
    ns = f"sec-{target_index}"

    # Build the target/rendered tile pair for that band.
    def _band_edges() -> list[int]:
        return [0, *sorted(b for b in section_boundaries if 0 < b < tgt_h), tgt_h]

    def _crop_target_band() -> bytes:
        with Image.open(target_screenshot) as im:
            tgt = im.convert("RGB")
            edges = _band_edges()
            i = min(target_index, len(edges) - 2)
            y0, y1 = edges[i], edges[i + 1]
            crop = tgt.crop((0, y0, tgt.width, max(y0 + 1, y1)))
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            return buf.getvalue()

    target_tile = await asyncio.to_thread(_crop_target_band)

    # Render the current code (with assets) and crop the same band.
    render_temp = await asyncio.to_thread(
        materialize_code_dir, code, "brushup_render_", output_dir
    )
    try:
        from app.services.replicator.evaluation import render_page

        rendered_png = await render_page(render_temp, settings.EVAL_VIEWPORT_WIDTH)
    finally:
        shutil.rmtree(render_temp, ignore_errors=True)

    def _crop_rendered_band() -> bytes:
        gen = Image.open(io.BytesIO(rendered_png)).convert("RGB")
        if gen.width != tgt_w and gen.width > 0:
            new_h = max(1, round(gen.height * tgt_w / gen.width))
            gen = gen.resize((tgt_w, new_h), Image.Resampling.LANCZOS)
        edges = _band_edges()
        i = min(target_index, len(edges) - 2)
        y0, y1 = edges[i], edges[i + 1]
        g0 = min(y0, gen.height)
        g1 = min(max(y0 + 1, y1), gen.height)
        if g1 <= g0:
            g0 = max(0, gen.height - 1)
            g1 = gen.height
        crop = gen.crop((0, g0, gen.width, g1))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        return buf.getvalue()

    rendered_tile = await asyncio.to_thread(_crop_rendered_band)

    section_code = _extract_section_fragment(code, target_index)
    origin = "live page" if used_live_target else "stored screenshot"
    defect_summary = (
        f"ブラッシュアップ（{origin}基準）: セクション {target_index}（.{ns}）の視覚類似度が "
        f"{before_eval.visual_sections[target_index]:.1f}% と最も低いです。"
        f"2枚の画像（目標=実ページ / 現状=生成物）の差異を最小修正で埋めてください。"
    )

    patches = await request_patches(
        image_generator,
        target_tile_b64=base64.standard_b64encode(target_tile).decode("utf-8"),
        rendered_tile_b64=base64.standard_b64encode(rendered_tile).decode("utf-8"),
        section_code=section_code,
        defect_summary=defect_summary,
        ns=ns,
    )
    candidate_code, patch_records = apply_patches(code, patches, ns)
    applied = [r for r in patch_records if r.get("applied")]
    if not applied:
        logger.info("Brush-up: no patches applied; nothing to adopt.")
        await _append_brushup_metrics(
            job_id, before_eval.to_dict(), None,
            adopted=False, reason="no patches applied",
        )
        return False

    adopted = await _ratchet_apply_brushup(
        job_id=job_id,
        output_dir=output_dir,
        screenshot_path=target_screenshot,
        candidate_html=candidate_code["html"],
        candidate_css=candidate_code["css"],
        candidate_js=candidate_code["js"],
        html_file=html_file,
        css_file=css_file,
        js_file=js_file,
        section_boundaries=section_boundaries,
    )
    logger.info(
        "Brush-up %s (target=%s, section=%d)",
        "adopted" if adopted else "discarded by ratchet",
        origin, target_index,
    )
    return adopted


async def _ratchet_apply_brushup(
    *,
    job_id: str,
    output_dir: str,
    screenshot_path: Optional[str],
    candidate_html: str,
    candidate_css: str,
    candidate_js: str,
    html_file: str,
    css_file: str,
    js_file: str,
    section_boundaries: Optional[list[int]] = None,
) -> bool:
    """Evaluate the current output_dir vs. a brush-up candidate and adopt the
    candidate only under the tolerance-band ratchet (meaningful CFS gain AND no
    section drops more than the noise floor below the pre-brush-up scores).

    On evaluation failure (e.g. Playwright unavailable), the candidate is
    conservatively rejected: an unmeasurable change is not adopted.

    Records both evaluations into the job's metrics_json (appending to any
    existing "iterations" list), independent of the adoption outcome.

    section_boundaries: the same K-band split used by the brush-up loop, so the
    before/after section scores are comparable. None -> evaluate's default
    equal split.
    """
    if not screenshot_path:
        logger.warning("No screenshot path available for ratchet evaluation; discarding brush-up candidate.")
        return False

    from app.services.replicator.file_resolver import find_source_html_path

    source_html_path = await find_source_html_path(job_id)

    try:
        before_eval = await evaluate(
            output_dir, screenshot_path, source_html_path,
            section_boundaries=section_boundaries,
        )
    except Exception as e:
        logger.warning(f"Ratchet: failed to evaluate current output_dir ({e}); discarding brush-up candidate.")
        return False

    # Materialize the candidate WITH the job's assets/ (symlink/copy) so it is
    # evaluated on equal footing with output_dir: without assets the candidate
    # renders with 404 images and fails the asset_coverage existence check,
    # scoring ~10pt low and being rejected by the ratchet regardless of merit.
    # Lazy import: replicator_runner imports this module at load time, so a
    # top-level import here would be circular.
    from app.services.replicator_runner import materialize_code_dir

    temp_dir = await asyncio.to_thread(
        materialize_code_dir,
        {"html": candidate_html, "css": candidate_css, "js": candidate_js},
        "brushup_eval_",
        output_dir,
    )
    try:
        try:
            after_eval = await evaluate(
                temp_dir, screenshot_path, source_html_path,
                section_boundaries=section_boundaries,
            )
        except Exception as e:
            logger.warning(f"Ratchet: failed to evaluate brush-up candidate ({e}); discarding.")
            await _append_brushup_metrics(job_id, before_eval.to_dict(), None, adopted=False, reason=f"candidate evaluation failed: {e}")
            return False

        adopted = _brushup_ratchet_ok(before_eval, after_eval)
        reason = (
            f"adopted: cfs +{after_eval.cfs - before_eval.cfs:.2f} "
            f"(>= margin {settings.RATCHET_CFS_ADOPT_MARGIN}) and all sections within "
            f"{settings.RATCHET_SECTION_TOLERANCE}pt of the pre-brush-up floor"
            if adopted
            else f"rejected by ratchet (before_cfs={before_eval.cfs}, after_cfs={after_eval.cfs}, "
                 f"margin={settings.RATCHET_CFS_ADOPT_MARGIN}, tolerance={settings.RATCHET_SECTION_TOLERANCE}, "
                 f"before_sections={before_eval.visual_sections}, after_sections={after_eval.visual_sections})"
        )

        await _append_brushup_metrics(job_id, before_eval.to_dict(), after_eval.to_dict(), adopted=adopted, reason=reason)

        if not adopted:
            logger.info(f"Ratchet: brush-up candidate discarded. {reason}")
            return False

        # Adopted: overwrite the real output files with the candidate.
        async with aiofiles.open(html_file, 'w', encoding='utf-8') as f:
            await f.write(candidate_html)
        async with aiofiles.open(css_file, 'w', encoding='utf-8') as f:
            await f.write(candidate_css)
        async with aiofiles.open(js_file, 'w', encoding='utf-8') as f:
            await f.write(candidate_js)

        return True
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


async def _append_brushup_metrics(
    job_id: str,
    before_dict: dict,
    after_dict: Optional[dict],
    *,
    adopted: bool,
    reason: str,
) -> None:
    """Append a brushup iteration record to the job's existing metrics_json.

    Reads the current metrics_json (if any) via get_replication_job, appends
    to its "iterations" list, and writes it back via update_replication_metrics.
    If adopted, the top-level "cfs" is updated to the after-score (so
    similarity_score reflects the brush-up); otherwise the existing "cfs" is
    preserved.
    """
    job = await get_replication_job(job_id)
    metrics: dict = {}
    if job is not None and job.metrics_json:
        try:
            metrics = json.loads(str(job.metrics_json))
        except (json.JSONDecodeError, TypeError):
            logger.warning(f"Existing metrics_json for job {job_id} is not valid JSON; starting fresh.")
            metrics = {}

    iterations = metrics.setdefault("iterations", [])
    iterations.append({
        "stage": "brushup",
        "adopted": adopted,
        "reason": reason,
        "eval_before": before_dict,
        "eval_after": after_dict,
    })

    if adopted and after_dict is not None:
        metrics["cfs"] = after_dict["cfs"]
        metrics["final"] = after_dict

    await update_replication_metrics(job_id, metrics)


def extract_code_blocks(text: str) -> dict:
    """
    Extract code blocks from Claude API response.

    Args:
        text: Claude API response text

    Returns:
        {'html': str, 'css': str, 'js': str}
    """
    result = {'html': '', 'css': '', 'js': ''}

    # HTML extraction
    html_match = re.search(r'```html:index\.html\s*\n(.*?)```', text, re.DOTALL)
    if not html_match:
        html_match = re.search(r'```html\s*\n(.*?)```', text, re.DOTALL)
    if html_match:
        result['html'] = html_match.group(1).strip()

    # CSS extraction
    css_match = re.search(r'```css:styles\.css\s*\n(.*?)```', text, re.DOTALL)
    if not css_match:
        css_match = re.search(r'```css\s*\n(.*?)```', text, re.DOTALL)
    if css_match:
        result['css'] = css_match.group(1).strip()

    # JavaScript extraction
    js_match = re.search(r'```javascript:script\.js\s*\n(.*?)```', text, re.DOTALL)
    if not js_match:
        js_match = re.search(r'```javascript\s*\n(.*?)```', text, re.DOTALL)
    if not js_match:
        js_match = re.search(r'```js\s*\n(.*?)```', text, re.DOTALL)
    if js_match:
        result['js'] = js_match.group(1).strip()

    return result
