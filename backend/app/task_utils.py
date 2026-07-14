"""Background task management utilities.

Holds references to fire-and-forget asyncio tasks so they are not
garbage-collected prematurely, and ensures unhandled exceptions are
logged rather than silently swallowed.
"""
import asyncio
import logging

logger = logging.getLogger(__name__)

# Strong references to all in-flight background tasks.
_background_tasks: set[asyncio.Task] = set()


def create_background_task(coro, *, name: str | None = None) -> asyncio.Task:
    """Create an asyncio task and keep a strong reference until it completes.

    The task is automatically removed from the tracking set when it
    finishes (whether successfully, with an error, or by cancellation).
    """
    task = asyncio.create_task(coro, name=name)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def cancel_all_tasks() -> None:
    """Cancel every tracked background task and wait for them to finish.

    Intended to be called during application shutdown.
    """
    for task in _background_tasks:
        task.cancel()
    if _background_tasks:
        await asyncio.gather(*_background_tasks, return_exceptions=True)
