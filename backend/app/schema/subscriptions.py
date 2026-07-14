"""GraphQL Subscription resolvers."""
from typing import AsyncGenerator

import strawberry

from app.schema.converters import record_model_to_type
from app.schema.enums import JobStatusEnum
from app.schema.types import JobProgress, Record
from app.services.pubsub import (
    subscribe_to_job_progress,
    subscribe_to_record_update,
    unsubscribe_from_job_progress,
    unsubscribe_from_record_update,
)


@strawberry.type
class Subscription:
    @strawberry.subscription
    async def job_progress(
        self, job_id: strawberry.ID
    ) -> AsyncGenerator[JobProgress, None]:
        """Real-time job progress delivery."""
        queue = await subscribe_to_job_progress(job_id)
        try:
            while True:
                progress_data = await queue.get()
                yield JobProgress(
                    job_id=progress_data["job_id"],
                    status=JobStatusEnum(progress_data["status"]),
                    total_items=progress_data["total_items"],
                    processed_items=progress_data["processed_items"],
                    current_record=None  # To be implemented in Phase 3
                )
        finally:
            await unsubscribe_from_job_progress(job_id, queue)

    @strawberry.subscription
    async def record_update(
        self, job_id: strawberry.ID
    ) -> AsyncGenerator[Record, None]:
        """Real-time record update delivery."""
        queue = await subscribe_to_record_update(job_id)
        try:
            while True:
                record = await queue.get()
                yield record_model_to_type(record)
        finally:
            await unsubscribe_from_record_update(job_id, queue)
