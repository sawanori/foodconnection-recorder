"""
Pydantic schemas for structured outputs (task_003).

These models back the Claude structured-outputs feature: the JSON schema produced
from each model is passed to the Messages API via ``output_config.format`` so the
API guarantees the response text is schema-conformant JSON. Responses are received
with ``json.loads`` -> ``Model.model_validate``.

Every model uses ``ConfigDict(extra="forbid")`` so that ``model_json_schema()``
emits ``additionalProperties: false`` on every object (required by the structured
outputs API). ``json_schema_for`` additionally enforces this invariant defensively
and drops cosmetic ``title`` keys the API does not need.
"""
from typing import Any, Dict, List, Type

from pydantic import BaseModel, ConfigDict


class GenerationResult(BaseModel):
    """HTML/CSS/JS generation output."""

    model_config = ConfigDict(extra="forbid")

    html: str
    css: str
    js: str


class SectionSpec(BaseModel):
    """A single vertical section detected in a screenshot."""

    model_config = ConfigDict(extra="forbid")

    name: str
    y_start: int
    y_end: int
    description: str


class ImageRegion(BaseModel):
    """A bounding box for an image/asset region within the screenshot."""

    model_config = ConfigDict(extra="forbid")

    x: int
    y: int
    width: int
    height: int
    kind: str


class AnalysisResult(BaseModel):
    """Structured screenshot analysis output."""

    model_config = ConfigDict(extra="forbid")

    sections: List[SectionSpec]
    image_regions: List[ImageRegion]
    palette: List[str]
    notes: str


def _enforce_additional_properties_false(node: Any) -> None:
    """Recursively enforce additionalProperties:false on every object node.

    Pydantic's ``extra="forbid"`` already emits this, but the structured-outputs
    API rejects any object schema lacking it, so we guarantee it defensively and
    strip cosmetic ``title`` keys the API does not use.
    """
    if isinstance(node, dict):
        node.pop("title", None)
        if node.get("type") == "object":
            node["additionalProperties"] = False
        for value in node.values():
            _enforce_additional_properties_false(value)
    elif isinstance(node, list):
        for item in node:
            _enforce_additional_properties_false(item)


def json_schema_for(model: Type[BaseModel]) -> Dict[str, Any]:
    """Return an API-ready JSON schema for a Pydantic model.

    All object nodes are guaranteed to carry ``additionalProperties: false`` and
    a ``required`` list (via ``extra="forbid"``); ``title`` keys are removed.
    """
    schema = model.model_json_schema()
    _enforce_additional_properties_false(schema)
    return schema
