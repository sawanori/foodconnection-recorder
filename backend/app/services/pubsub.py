import asyncio
import logging
from typing import Dict, List

logger = logging.getLogger(__name__)

# Configuration constants
MAX_QUEUE_SIZE = 100
MAX_SUBSCRIBERS_PER_JOB = 10

# Global subscriber dictionaries
_job_progress_subscribers: Dict[str, List[asyncio.Queue]] = {}
_record_update_subscribers: Dict[str, List[asyncio.Queue]] = {}


async def subscribe_to_job_progress(job_id: str) -> asyncio.Queue:
    """
    Subscribe to job progress updates.

    Args:
        job_id: Job ID

    Returns:
        Queue to receive updates

    Raises:
        ValueError: When subscriber limit is exceeded for the job_id
    """
    if job_id not in _job_progress_subscribers:
        _job_progress_subscribers[job_id] = []

    if len(_job_progress_subscribers[job_id]) >= MAX_SUBSCRIBERS_PER_JOB:
        logger.warning(
            "Job progress subscriber limit reached for job_id=%s (max=%d)",
            job_id, MAX_SUBSCRIBERS_PER_JOB,
        )
        raise ValueError(
            f"Job progress subscriber limit ({MAX_SUBSCRIBERS_PER_JOB}) "
            f"exceeded for job_id={job_id}"
        )

    queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    _job_progress_subscribers[job_id].append(queue)
    logger.debug("Subscribed to job progress: job_id=%s (total=%d)", job_id, len(_job_progress_subscribers[job_id]))
    return queue


async def unsubscribe_from_job_progress(job_id: str, queue: asyncio.Queue):
    """
    Unsubscribe from job progress updates.

    Args:
        job_id: Job ID
        queue: Queue obtained during subscription
    """
    if job_id in _job_progress_subscribers:
        if queue in _job_progress_subscribers[job_id]:
            _job_progress_subscribers[job_id].remove(queue)
            logger.debug("Unsubscribed from job progress: job_id=%s (remaining=%d)", job_id, len(_job_progress_subscribers[job_id]))


async def publish_job_progress(job_id: str, progress: dict):
    """
    Publish job progress to all subscribers (non-blocking).

    Args:
        job_id: Job ID
        progress: Progress information (dict)
    """
    if job_id in _job_progress_subscribers:
        for queue in _job_progress_subscribers[job_id]:
            try:
                queue.put_nowait(progress)
            except asyncio.QueueFull:
                logger.warning(
                    "Queue full for job progress subscriber: job_id=%s, dropping message",
                    job_id,
                )


async def subscribe_to_record_update(job_id: str) -> asyncio.Queue:
    """
    Subscribe to record updates.

    Args:
        job_id: Job ID

    Returns:
        Queue to receive updates

    Raises:
        ValueError: When subscriber limit is exceeded for the job_id
    """
    if job_id not in _record_update_subscribers:
        _record_update_subscribers[job_id] = []

    if len(_record_update_subscribers[job_id]) >= MAX_SUBSCRIBERS_PER_JOB:
        logger.warning(
            "Record update subscriber limit reached for job_id=%s (max=%d)",
            job_id, MAX_SUBSCRIBERS_PER_JOB,
        )
        raise ValueError(
            f"Record update subscriber limit ({MAX_SUBSCRIBERS_PER_JOB}) "
            f"exceeded for job_id={job_id}"
        )

    queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    _record_update_subscribers[job_id].append(queue)
    logger.debug("Subscribed to record update: job_id=%s (total=%d)", job_id, len(_record_update_subscribers[job_id]))
    return queue


async def unsubscribe_from_record_update(job_id: str, queue: asyncio.Queue):
    """
    Unsubscribe from record updates.

    Args:
        job_id: Job ID
        queue: Queue obtained during subscription
    """
    if job_id in _record_update_subscribers:
        if queue in _record_update_subscribers[job_id]:
            _record_update_subscribers[job_id].remove(queue)
            logger.debug("Unsubscribed from record update: job_id=%s (remaining=%d)", job_id, len(_record_update_subscribers[job_id]))


async def publish_record_update(job_id: str, record):
    """
    Publish record update to all subscribers (non-blocking).

    Args:
        job_id: Job ID
        record: Record information
    """
    if job_id in _record_update_subscribers:
        for queue in _record_update_subscribers[job_id]:
            try:
                queue.put_nowait(record)
            except asyncio.QueueFull:
                logger.warning(
                    "Queue full for record update subscriber: job_id=%s, dropping message",
                    job_id,
                )


def cleanup_job(job_id: str):
    """
    Remove all subscribers for a given job_id from both subscriber dicts.

    Should be called when a job completes (success or failure) to prevent
    subscriber leak.

    Args:
        job_id: Job ID to clean up
    """
    progress_count = 0
    record_count = 0

    if job_id in _job_progress_subscribers:
        progress_count = len(_job_progress_subscribers[job_id])
        del _job_progress_subscribers[job_id]

    if job_id in _record_update_subscribers:
        record_count = len(_record_update_subscribers[job_id])
        del _record_update_subscribers[job_id]

    if progress_count or record_count:
        logger.info(
            "Cleaned up subscribers for job_id=%s: progress=%d, record=%d",
            job_id, progress_count, record_count,
        )
