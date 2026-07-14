"""GraphQL Enum definitions.

Wraps models.py Enums as Strawberry GraphQL enums and defines
standalone enums used in inputs.
"""
from enum import Enum

import strawberry

from app.models import JobStatus, RecordStatus, ReplicationStatus

# Wrap models.py Enums as Strawberry GraphQL enums (no duplication)
JobStatusEnum = strawberry.enum(JobStatus, name="JobStatusEnum")
RecordStatusEnum = strawberry.enum(RecordStatus, name="RecordStatusEnum")
ReplicationStatusEnum = strawberry.enum(ReplicationStatus, name="ReplicationStatusEnum")


@strawberry.enum
class ImageGeneratorModelEnum(Enum):
    CLAUDE = "claude"
    GEMINI = "gemini"
