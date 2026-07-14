"""
File resolver for replication jobs.

Handles searching for screenshots, HTML files, video files, and URL info
within job input folders.
"""
import glob
import logging
import os
import re
from typing import Optional, cast

import aiofiles
from sqlalchemy import select

from app.database import get_session
from app.models import ReplicationJobModel
from app.services.replicator.base_image_generator import ImageGenerationError

logger = logging.getLogger(__name__)


def find_png_files(input_folder: str) -> list[str]:
    """Search for PNG files in the input folder.

    Common function used by both mutations and file_resolver.

    Search priority:
    1. screenshots/ subdirectory (priority)
    2. Folder root (backward compatibility)
    3. Recursive search (fallback)

    Args:
        input_folder: Path to the input folder to search.

    Returns:
        List of found PNG file paths. Empty list if none found.
    """
    # Pattern 1: Search screenshots/ subdirectory (priority)
    png_files = glob.glob(os.path.join(input_folder, "screenshots", "*.png"))

    # Pattern 2: Search root folder (backward compatibility)
    if not png_files:
        png_files = glob.glob(os.path.join(input_folder, "*.png"))

    # Pattern 3: Recursive search (fallback)
    if not png_files:
        png_files = glob.glob(os.path.join(input_folder, "**", "*.png"), recursive=True)

    return png_files


async def find_screenshot(job_id: str) -> str:
    """
    Search for a screenshot image in the job's input folder.

    Search order:
    1. screenshots/ subfolder (priority)
    2. Input folder root (backward compatibility)
    3. Recursive search (fallback)

    Args:
        job_id: Job ID

    Returns:
        Path to the screenshot image

    Raises:
        ImageGenerationError: If no image is found
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        input_folder = job.input_folder

    png_files = find_png_files(input_folder)

    if not png_files:
        raise ImageGenerationError(
            f"No PNG files found in: {input_folder}\n"
            f"Searched: screenshots/, root, and subdirectories"
        )

    # Prefer files containing "_screenshot"
    screenshot_files = [f for f in png_files if "_screenshot" in os.path.basename(f)]
    if screenshot_files:
        image_path = screenshot_files[0]
    else:
        image_path = png_files[0]

    logger.info(f"Found screenshot: {image_path}")
    return image_path


async def read_html_file(job_id: str) -> Optional[str]:
    """
    Search for and read an HTML file from the job's input folder.

    Args:
        job_id: Job ID

    Returns:
        HTML content string, or None if not found
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        input_folder = job.input_folder

    # Prefer _source.html
    html_files = glob.glob(os.path.join(input_folder, "*_source.html"))
    if not html_files:
        html_files = glob.glob(os.path.join(input_folder, "*.html"))

    if not html_files:
        logger.info("No HTML source file found.")
        return None

    html_path = html_files[0]
    logger.info(f"Found HTML source: {html_path}")
    try:
        async with aiofiles.open(html_path, 'r', encoding='utf-8') as f:
            return cast(str, await f.read())
    except Exception as e:
        logger.warning(f"Failed to read HTML file: {e}")
        return None


async def find_source_html_path(job_id: str) -> Optional[str]:
    """
    Search for the source HTML file path in the job's input folder.

    Uses the same glob priority as read_html_file (prefer *_source.html,
    fall back to any *.html), but returns the path instead of the content
    so callers (e.g. the evaluation harness) can pass it directly.

    Args:
        job_id: Job ID

    Returns:
        Path to the source HTML file, or None if not found
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        input_folder = job.input_folder

    # Prefer _source.html
    html_files = glob.glob(os.path.join(input_folder, "*_source.html"))
    if not html_files:
        html_files = glob.glob(os.path.join(input_folder, "*.html"))

    if not html_files:
        logger.info("No HTML source file found for evaluation.")
        return None

    html_path = html_files[0]
    logger.info(f"Found HTML source for evaluation: {html_path}")
    return html_path


async def find_video_file(job_id: str) -> Optional[str]:
    """
    Search for a video file in the job's input folder.

    Search order:
    1. videos/ subfolder (priority)
    2. Input folder root (backward compatibility)

    Args:
        job_id: Job ID

    Returns:
        Path to the video file, or None if not found
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        input_folder = job.input_folder

    # Pattern 1: Search videos/ subfolder for .webm (priority)
    webm_files = glob.glob(os.path.join(input_folder, "videos", "*.webm"))

    # Pattern 2: Search root folder for .webm (backward compatibility)
    if not webm_files:
        webm_files = glob.glob(os.path.join(input_folder, "*.webm"))
        if webm_files:
            logger.info("Found WEBM files in root folder (legacy structure)")

    if webm_files:
        logger.info(f"Found video: {webm_files[0]}")
        return webm_files[0]

    # Pattern 3: Search videos/ subfolder for .mp4
    mp4_files = glob.glob(os.path.join(input_folder, "videos", "*.mp4"))

    # Pattern 4: Search root folder for .mp4
    if not mp4_files:
        mp4_files = glob.glob(os.path.join(input_folder, "*.mp4"))

    if mp4_files:
        logger.info(f"Found video: {mp4_files[0]}")
        return mp4_files[0]

    logger.info("No video file found.")
    return None


async def read_url_file(job_id: str, screenshot_path: str) -> Optional[str]:
    """
    Read the URL info file corresponding to a screenshot.

    Search order:
    1. Extract URL from FireShot filename ([domain.com] format)
    2. {base_name}_url.txt (matching recording file)
    3. source_url.txt (legacy format)
    4. DB-stored source_url (fallback)

    Args:
        job_id: Job ID
        screenshot_path: Path to the found screenshot

    Returns:
        URL string, or None if not found
    """
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        input_folder = job.input_folder

    # Get base name from screenshot filename
    screenshot_basename = os.path.basename(screenshot_path)

    # Extract URL from FireShot filename ([domain.com] format)
    # e.g. "FireShot Capture 011 - Title - [www.example.com].png"
    fireshot_pattern = r'\[([^\]]+\.[^\]]+)\]'
    fireshot_match = re.search(fireshot_pattern, screenshot_basename)
    if fireshot_match:
        domain = fireshot_match.group(1)
        extracted_url = f"https://{domain}"
        logger.info(f"Extracted URL from FireShot filename: {extracted_url}")
        return extracted_url

    base_name = screenshot_basename.replace("_screenshot.png", "").replace(".png", "")

    # Search for corresponding URL info file
    url_file_patterns = [
        os.path.join(input_folder, f"{base_name}_url.txt"),  # Priority
        os.path.join(input_folder, "source_url.txt"),        # Legacy
    ]

    for url_file_path in url_file_patterns:
        if not os.path.exists(url_file_path):
            continue

        try:
            async with aiofiles.open(url_file_path, 'r', encoding='utf-8') as f:
                content = cast(str, await f.read())

            # Parse URL=... format
            for line in content.split('\n'):
                if line.startswith('URL='):
                    url = line.replace('URL=', '').strip()
                    logger.info(f"Found source URL from file: {url}")
                    return url

            # Legacy format (first line is URL)
            lines = content.strip().split('\n')
            if lines and lines[0].startswith('http'):
                logger.info(f"Found source URL (legacy format): {lines[0]}")
                return lines[0]

        except Exception as e:
            logger.warning(f"Failed to read URL file {url_file_path}: {e}")
            continue

    # Fallback: get from DB
    async with get_session() as session:
        result = await session.execute(
            select(ReplicationJobModel).where(ReplicationJobModel.id == job_id)
        )
        job = result.scalar_one()
        if job.source_url:
            logger.info(f"Using source URL from database: {job.source_url}")
            return cast(str, job.source_url)

    logger.info("No URL info found (file or database)")
    return None
