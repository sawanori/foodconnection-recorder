"""GraphQL Input type definitions."""
from typing import Optional

import strawberry

from app.schema.enums import ImageGeneratorModelEnum


@strawberry.input
class CreateJobInput:
    start_page: int
    end_page: int
    output_dir: str


@strawberry.input
class CreateSingleUrlJobInput:
    url: str
    output_dir: str


@strawberry.input
class CreateReplicationJobInput:
    input_folder: str  # Input folder path (containing .png files)
    output_dir: str
    model: Optional[ImageGeneratorModelEnum] = None  # Model to use (default: Claude)
    source_url: Optional[str] = None  # Reference URL for brush-up
