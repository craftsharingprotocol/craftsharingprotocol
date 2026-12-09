"""Internal schema for portable Craft catalog entries."""

from typing import Annotated

from pydantic import Field

from csp_sdk.model._metadata import (
    Contexts,
    CraftId,
    DateTime,
    Description,
    Digest,
    Kinds,
    Name,
    Schema,
    Tags,
    UnpinnedCraftUriText,
    checked,
    unique,
)
from csp_sdk.model._records import LifecycleSchema
from csp_sdk.model.identity import UserUri


class SummaryMetadata(Schema):
    """Revision metadata carried by discovery summaries."""

    description: Description
    kinds: Kinds
    tags: Tags | None = None
    applicability_contexts: Annotated[Contexts, Field(min_length=1)] | None = Field(
        default=None, alias="applicability_contexts"
    )
    exclusion_contexts: Contexts | None = Field(default=None, alias="exclusion_contexts")


class _SummaryFields(SummaryMetadata):
    updated_at: DateTime = Field(alias="updated_at")
    authors: Annotated[list[UserUri], Field(min_length=1, json_schema_extra={"uniqueItems": True}), checked(unique)]


class SearchSummarySchema(_SummaryFields):
    id: CraftId
    uri: UnpinnedCraftUriText
    default_revision_name: Name
    default_revision_digest: Digest
    deprecated: bool


class CraftSummarySchema(_SummaryFields):
    default_revision_name: Name
    default_revision_digest: Digest
    default_revision_revoked: bool
    deprecated: LifecycleSchema | None = None
