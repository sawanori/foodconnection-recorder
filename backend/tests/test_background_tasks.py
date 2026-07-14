"""Tests for background task management utilities."""
import asyncio

import pytest

from app.task_utils import _background_tasks, cancel_all_tasks, create_background_task


@pytest.fixture(autouse=True)
def clear_background_tasks():
    """Ensure _background_tasks set is clean before and after each test."""
    _background_tasks.clear()
    yield
    _background_tasks.clear()


@pytest.mark.asyncio
async def test_create_background_task_tracks_task():
    """Task should be added to _background_tasks when created."""

    async def dummy():
        await asyncio.sleep(10)

    task = create_background_task(dummy(), name="test-track")
    assert task in _background_tasks
    assert task.get_name() == "test-track"

    # Cleanup
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@pytest.mark.asyncio
async def test_task_removed_on_completion():
    """Task should be removed from _background_tasks after completion."""

    async def quick():
        return 42

    task = create_background_task(quick(), name="test-complete")
    assert task in _background_tasks

    # Wait for completion
    await task

    # Give event loop a chance to run the done callback
    await asyncio.sleep(0)

    assert task not in _background_tasks


@pytest.mark.asyncio
async def test_cancel_all_tasks():
    """cancel_all_tasks should cancel all tracked background tasks."""

    async def long_running():
        await asyncio.sleep(100)

    task1 = create_background_task(long_running(), name="cancel-1")
    task2 = create_background_task(long_running(), name="cancel-2")

    assert len(_background_tasks) == 2

    await cancel_all_tasks()

    assert task1.cancelled()
    assert task2.cancelled()
    # After cancellation and gathering, the set should be empty
    assert len(_background_tasks) == 0


@pytest.mark.asyncio
async def test_task_removed_on_exception():
    """Task should be removed from _background_tasks even if it raises."""

    async def failing():
        raise RuntimeError("intentional error")

    task = create_background_task(failing(), name="test-error")
    assert task in _background_tasks

    # Wait for the task to finish (it will raise)
    with pytest.raises(RuntimeError, match="intentional error"):
        await task

    # Give event loop a chance to run the done callback
    await asyncio.sleep(0)

    assert task not in _background_tasks


@pytest.mark.asyncio
async def test_create_background_task_without_name():
    """Task creation should work without specifying a name."""

    async def dummy():
        await asyncio.sleep(10)

    task = create_background_task(dummy())
    assert task in _background_tasks

    # Cleanup
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
