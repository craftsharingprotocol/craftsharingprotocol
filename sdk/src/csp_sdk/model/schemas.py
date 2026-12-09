"""Document JSON Schemas from the same validators used by model parsing."""

from typing import Any

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema

from csp_sdk.model._metadata import Metadata
from csp_sdk.model.store import _Store

_MODELS: dict[str, type[BaseModel]] = {
    "craft_metadata": Metadata,
    "store_metadata": _Store,
}


def schema_names() -> tuple[str, ...]:
    """Return supported document schema names in display order."""
    return tuple(_MODELS)


def document_schema(name: str) -> dict[str, Any]:
    """Return a detached JSON Schema; raise KeyError for an unknown document name.

    Schemas describe document structure. Model parsing also checks semantic rules.
    """
    return {"$schema": GenerateJsonSchema.schema_dialect, **_MODELS[name].model_json_schema(by_alias=True)}
