"""Tests for PubSub hardening (Phase 3-1).

Covers:
- Queue size limit (maxsize=100)
- Subscriber count limit (max 10 per job_id)
- Non-blocking publish (QueueFull handling)
- cleanup_job functionality
- Logging
"""
import asyncio
import logging

import pytest

from app.services.pubsub import (
    MAX_QUEUE_SIZE,
    MAX_SUBSCRIBERS_PER_JOB,
    _job_progress_subscribers,
    _record_update_subscribers,
    cleanup_job,
    publish_job_progress,
    publish_record_update,
    subscribe_to_job_progress,
    subscribe_to_record_update,
    unsubscribe_from_job_progress,
    unsubscribe_from_record_update,
)


@pytest.fixture(autouse=True)
def clear_subscribers():
    """Clear all subscribers before and after each test."""
    _job_progress_subscribers.clear()
    _record_update_subscribers.clear()
    yield
    _job_progress_subscribers.clear()
    _record_update_subscribers.clear()


class TestQueueSizeLimit:
    """Queue should have a maxsize of MAX_QUEUE_SIZE (100)."""

    @pytest.mark.asyncio
    async def test_job_progress_queue_has_maxsize(self):
        queue = await subscribe_to_job_progress("job-1")
        assert queue.maxsize == MAX_QUEUE_SIZE

    @pytest.mark.asyncio
    async def test_record_update_queue_has_maxsize(self):
        queue = await subscribe_to_record_update("job-1")
        assert queue.maxsize == MAX_QUEUE_SIZE

    @pytest.mark.asyncio
    async def test_maxsize_constant_value(self):
        assert MAX_QUEUE_SIZE == 100


class TestSubscriberCountLimit:
    """Max 10 subscribers per job_id."""

    @pytest.mark.asyncio
    async def test_max_subscribers_constant_value(self):
        assert MAX_SUBSCRIBERS_PER_JOB == 10

    @pytest.mark.asyncio
    async def test_job_progress_allows_up_to_max_subscribers(self):
        queues = []
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            q = await subscribe_to_job_progress("job-1")
            queues.append(q)
        assert len(queues) == MAX_SUBSCRIBERS_PER_JOB
        assert all(q is not None for q in queues)

    @pytest.mark.asyncio
    async def test_job_progress_rejects_over_max_subscribers(self):
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            await subscribe_to_job_progress("job-1")
        with pytest.raises(ValueError, match="subscriber limit"):
            await subscribe_to_job_progress("job-1")

    @pytest.mark.asyncio
    async def test_record_update_allows_up_to_max_subscribers(self):
        queues = []
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            q = await subscribe_to_record_update("job-1")
            queues.append(q)
        assert len(queues) == MAX_SUBSCRIBERS_PER_JOB

    @pytest.mark.asyncio
    async def test_record_update_rejects_over_max_subscribers(self):
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            await subscribe_to_record_update("job-1")
        with pytest.raises(ValueError, match="subscriber limit"):
            await subscribe_to_record_update("job-1")

    @pytest.mark.asyncio
    async def test_different_job_ids_have_separate_limits(self):
        """Each job_id has its own independent subscriber limit."""
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            await subscribe_to_job_progress("job-1")
        # Different job_id should still accept subscribers
        queue = await subscribe_to_job_progress("job-2")
        assert queue is not None

    @pytest.mark.asyncio
    async def test_unsubscribe_frees_slot(self):
        """After unsubscribing, a new subscriber can join."""
        queues = []
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            q = await subscribe_to_job_progress("job-1")
            queues.append(q)

        # Unsubscribe one
        await unsubscribe_from_job_progress("job-1", queues[0])

        # Should now accept a new subscriber
        new_queue = await subscribe_to_job_progress("job-1")
        assert new_queue is not None


class TestNonBlockingPublish:
    """Publish should use put_nowait and handle QueueFull gracefully."""

    @pytest.mark.asyncio
    async def test_publish_job_progress_delivers_message(self):
        queue = await subscribe_to_job_progress("job-1")
        await publish_job_progress("job-1", {"status": "running"})
        msg = queue.get_nowait()
        assert msg == {"status": "running"}

    @pytest.mark.asyncio
    async def test_publish_record_update_delivers_message(self):
        queue = await subscribe_to_record_update("job-1")
        await publish_record_update("job-1", {"record": "data"})
        msg = queue.get_nowait()
        assert msg == {"record": "data"}

    @pytest.mark.asyncio
    async def test_publish_job_progress_full_queue_does_not_raise(self):
        """When queue is full, publish should log warning but not raise."""
        queue = await subscribe_to_job_progress("job-1")
        # Fill the queue
        for i in range(MAX_QUEUE_SIZE):
            queue.put_nowait({"i": i})
        assert queue.full()

        # This should NOT raise, just log a warning
        await publish_job_progress("job-1", {"overflow": True})

        # Queue should still be full with original items
        assert queue.qsize() == MAX_QUEUE_SIZE

    @pytest.mark.asyncio
    async def test_publish_record_update_full_queue_does_not_raise(self):
        """When queue is full, publish should log warning but not raise."""
        queue = await subscribe_to_record_update("job-1")
        for i in range(MAX_QUEUE_SIZE):
            queue.put_nowait({"i": i})
        assert queue.full()

        await publish_record_update("job-1", {"overflow": True})
        assert queue.qsize() == MAX_QUEUE_SIZE

    @pytest.mark.asyncio
    async def test_publish_full_queue_logs_warning(self, caplog):
        """Verify that a warning is logged when queue is full."""
        queue = await subscribe_to_job_progress("job-1")
        for i in range(MAX_QUEUE_SIZE):
            queue.put_nowait({"i": i})

        with caplog.at_level(logging.WARNING, logger="app.services.pubsub"):
            await publish_job_progress("job-1", {"overflow": True})

        assert any("Queue full" in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_publish_to_nonexistent_job_does_nothing(self):
        """Publishing to a job_id with no subscribers should be a no-op."""
        # Should not raise
        await publish_job_progress("nonexistent-job", {"data": 1})
        await publish_record_update("nonexistent-job", {"data": 1})

    @pytest.mark.asyncio
    async def test_publish_delivers_to_multiple_subscribers(self):
        """All subscribers for a job should receive the message."""
        q1 = await subscribe_to_job_progress("job-1")
        q2 = await subscribe_to_job_progress("job-1")

        await publish_job_progress("job-1", {"status": "done"})

        assert q1.get_nowait() == {"status": "done"}
        assert q2.get_nowait() == {"status": "done"}

    @pytest.mark.asyncio
    async def test_publish_skips_full_queue_delivers_to_others(self):
        """If one subscriber's queue is full, others should still receive."""
        q1 = await subscribe_to_job_progress("job-1")
        q2 = await subscribe_to_job_progress("job-1")

        # Fill q1
        for i in range(MAX_QUEUE_SIZE):
            q1.put_nowait({"i": i})

        await publish_job_progress("job-1", {"new": True})

        # q1 is full, message dropped
        assert q1.qsize() == MAX_QUEUE_SIZE
        # q2 should have received the message
        assert q2.get_nowait() == {"new": True}


class TestCleanupJob:
    """cleanup_job should remove all subscribers for a given job_id."""

    @pytest.mark.asyncio
    async def test_cleanup_removes_job_progress_subscribers(self):
        await subscribe_to_job_progress("job-1")
        await subscribe_to_job_progress("job-1")
        assert "job-1" in _job_progress_subscribers

        cleanup_job("job-1")

        assert "job-1" not in _job_progress_subscribers

    @pytest.mark.asyncio
    async def test_cleanup_removes_record_update_subscribers(self):
        await subscribe_to_record_update("job-1")
        assert "job-1" in _record_update_subscribers

        cleanup_job("job-1")

        assert "job-1" not in _record_update_subscribers

    @pytest.mark.asyncio
    async def test_cleanup_removes_from_both_dicts(self):
        await subscribe_to_job_progress("job-1")
        await subscribe_to_record_update("job-1")

        cleanup_job("job-1")

        assert "job-1" not in _job_progress_subscribers
        assert "job-1" not in _record_update_subscribers

    @pytest.mark.asyncio
    async def test_cleanup_does_not_affect_other_jobs(self):
        await subscribe_to_job_progress("job-1")
        await subscribe_to_job_progress("job-2")
        await subscribe_to_record_update("job-2")

        cleanup_job("job-1")

        assert "job-1" not in _job_progress_subscribers
        assert "job-2" in _job_progress_subscribers
        assert "job-2" in _record_update_subscribers

    @pytest.mark.asyncio
    async def test_cleanup_nonexistent_job_does_not_raise(self):
        """Cleaning up a job that has no subscribers should be a no-op."""
        cleanup_job("nonexistent-job")  # Should not raise

    @pytest.mark.asyncio
    async def test_cleanup_logs_info(self, caplog):
        await subscribe_to_job_progress("job-1")
        with caplog.at_level(logging.INFO, logger="app.services.pubsub"):
            cleanup_job("job-1")
        assert any("cleanup" in record.message.lower() or "Cleaned up" in record.message for record in caplog.records)


class TestLogging:
    """Verify that logging is used appropriately."""

    @pytest.mark.asyncio
    async def test_subscribe_logs_info(self, caplog):
        with caplog.at_level(logging.DEBUG, logger="app.services.pubsub"):
            await subscribe_to_job_progress("job-1")
        assert any("subscribe" in record.message.lower() or "job-1" in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_subscriber_limit_logs_warning(self, caplog):
        for _ in range(MAX_SUBSCRIBERS_PER_JOB):
            await subscribe_to_job_progress("job-1")

        with caplog.at_level(logging.WARNING, logger="app.services.pubsub"):
            with pytest.raises(ValueError):
                await subscribe_to_job_progress("job-1")

        assert any("limit" in record.message.lower() for record in caplog.records)


class TestBackwardCompatibility:
    """Ensure existing function signatures still work."""

    @pytest.mark.asyncio
    async def test_subscribe_unsubscribe_job_progress_flow(self):
        queue = await subscribe_to_job_progress("job-1")
        assert isinstance(queue, asyncio.Queue)

        await publish_job_progress("job-1", {"test": True})
        msg = queue.get_nowait()
        assert msg == {"test": True}

        await unsubscribe_from_job_progress("job-1", queue)
        assert queue not in _job_progress_subscribers.get("job-1", [])

    @pytest.mark.asyncio
    async def test_subscribe_unsubscribe_record_update_flow(self):
        queue = await subscribe_to_record_update("job-1")
        assert isinstance(queue, asyncio.Queue)

        await publish_record_update("job-1", {"record": "test"})
        msg = queue.get_nowait()
        assert msg == {"record": "test"}

        await unsubscribe_from_record_update("job-1", queue)
        assert queue not in _record_update_subscribers.get("job-1", [])
