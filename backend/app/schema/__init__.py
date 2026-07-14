"""GraphQL Schema package.

The original schema.py has been split by responsibility into submodules.
"""
import strawberry

from app.schema.mutations import Mutation
from app.schema.queries import Query
from app.schema.subscriptions import Subscription

schema = strawberry.Schema(
    query=Query,
    mutation=Mutation,
    subscription=Subscription,
)

# Backward compatibility: expose all public names so that
# ``from app.schema import <name>`` continues to work.
from app.schema.converters import (  # noqa: E402,F401
    job_model_to_type,
    record_model_to_type,
    replication_job_model_to_type,
)
from app.schema.enums import (  # noqa: E402,F401
    ImageGeneratorModelEnum,
    JobStatusEnum,
    RecordStatusEnum,
    ReplicationStatusEnum,
)
from app.schema.inputs import (  # noqa: E402,F401
    CreateJobInput,
    CreateReplicationJobInput,
    CreateSingleUrlJobInput,
)
from app.schema.types import Job, JobProgress, Record, ReplicationJob  # noqa: E402,F401
from app.schema.validators import validate_dir_name, validate_path_allowed  # noqa: E402,F401
