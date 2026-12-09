"""Strict wire shapes and lexical forms for literal-search evidence."""

import re
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, WithJsonSchema, model_validator

from csp_sdk.backend.contracts import BROWSER_URL, MAX_SEARCH_LIMIT
from csp_sdk.backend.listing import MAX_CURSOR_CHARS, MAX_LIST_LIMIT
from csp_sdk.backend.search import MAX_EXCERPT_CHARS, MAX_MATCHES
from csp_sdk.errors import ErrorDetails
from csp_sdk.model._catalog import SummaryMetadata
from csp_sdk.model._metadata import (
    DateTime,
    Digest,
    Kinds,
    Name,
    PinnedCraftUriText,
    Schema,
    StoreUriText,
    UnpinnedCraftUriText,
    checked,
    unique,
)
from csp_sdk.model._records import FILE_PATH, FilePath
from csp_sdk.model.identity import UserUri

ContentPath = Annotated[
    FilePath,
    Field(
        pattern=re.compile(r"^(CRAFT\.md|[^/]+/.+)(?![\s\S])"),
        json_schema_extra={"pattern": rf"(?=CRAFT\.md(?![\s\S])|[^/]+/){FILE_PATH}"},
    ),
]


class SearchSchema(Schema):
    """Shared search wire validation."""


Lines = Annotated[
    str,
    Field(pattern=re.compile(r"^[1-9][0-9]*:[1-9][0-9]*(?![\s\S])")),
]
Preview = Annotated[str, Field(min_length=1, max_length=MAX_EXCERPT_CHARS)]


class MetadataEvidence(SearchSchema):
    """A bounded preview from one independently searchable metadata value."""

    field: Literal["name", "description", "applicability_contexts", "tags"]
    text: Preview


class ContentEvidence(SearchSchema):
    """A bounded preview addressed by its inclusive source line range."""

    path: ContentPath
    lines: Lines
    text: Preview


class RevisionMetadata(Schema):
    """Revision metadata shared by listing and search."""

    name: Name
    kinds: Kinds


class SearchMetadata(SummaryMetadata):
    """Metadata used for search and filtering."""

    name: Name


class RevisionReference(Schema):
    """Identity of a selected Craft revision."""

    digest: Digest


class SearchRevision(RevisionReference):
    """Selected revision and its catalog attribution."""

    metadata: SearchMetadata
    authors: Annotated[list[UserUri], Field(min_length=1, json_schema_extra={"uniqueItems": True}), checked(unique)]


class BrowserUrlResult(Schema):
    """An optional backend-provided destination for user navigation."""

    browser_url: Annotated[str | None, WithJsonSchema({"type": "string", "pattern": BROWSER_URL})] = None

    @model_validator(mode="before")
    @classmethod
    def omit_absent_browser_url(cls, value: object) -> object:
        """Require an omitted field when the backend has no destination."""
        if isinstance(value, dict) and "browser_url" in value and value["browser_url"] is None:
            raise ValueError("omit absent browser_url")
        return value


class SearchCraft(BrowserUrlResult):
    """Craft projection for a search hit."""

    uri: UnpinnedCraftUriText
    revision: SearchRevision
    updated_at: DateTime
    deprecated: bool


class HitSchema(SearchSchema):
    """A search summary plus bounded search evidence."""

    craft: SearchCraft
    matches: Annotated[
        list[MetadataEvidence | ContentEvidence],
        Field(max_length=MAX_MATCHES),
    ]
    matches_truncated: bool


class SkippedFileSchema(SearchSchema):
    """A skipped file, addressed by its selected craft revision."""

    craft_uri: PinnedCraftUriText
    path: ContentPath
    reason: Literal["unsupported_media_type", "invalid_utf8", "file_too_large"]


class ResultLimitSchema(SearchSchema):
    """A global omission caused by the combined result limit."""

    reason: Literal["result_limit"]


class ErrorObjectSchema(SearchSchema):
    """A JSON-RPC error object whose details were decoded field by field."""

    code: Annotated[int, Field(strict=True)]
    message: str
    data: ErrorDetails | None = None


class FailureSchema(SearchSchema):
    """A store or backend-wide failure that did not stop the search."""

    error: ErrorObjectSchema
    store: Annotated[StoreUriText, Field(min_length=1)] | None = None


class ResultSchema(SearchSchema):
    """One bounded result with typed omission details and store failures."""

    hits: Annotated[list[HitSchema], Field(max_length=MAX_SEARCH_LIMIT)]
    skipped: list[Annotated[ResultLimitSchema | SkippedFileSchema, Field(discriminator="reason")]]
    errors: list[FailureSchema]


RESULT = TypeAdapter(ResultSchema)


ListCursor = Annotated[
    str,
    Field(
        min_length=1,
        max_length=MAX_CURSOR_CHARS,
        pattern=re.compile(r"^[A-Za-z0-9_-]+(?![\s\S])"),
        json_schema_extra={"pattern": "^[A-Za-z0-9_-]+$"},
    ),
]


class ListedRevision(RevisionReference):
    """Default revision described by a listing entry."""

    metadata: RevisionMetadata


class CraftListEntry(BrowserUrlResult):
    """Craft listing metadata and lifecycle status in a catalog snapshot."""

    uri: UnpinnedCraftUriText
    revision: ListedRevision
    updated_at: DateTime
    deprecated: bool
    default_revision_revoked: bool


class CraftList(Schema):
    """An ordered page of Craft summaries."""

    crafts: Annotated[list[CraftListEntry], Field(max_length=MAX_LIST_LIMIT)]
    next_cursor: ListCursor | None = Field(default=None, alias="next_cursor")


LIST = TypeAdapter(CraftList)
