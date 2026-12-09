"""Strict wire requests translated into portable operation arguments."""

import re
from functools import cache
from types import UnionType
from typing import Annotated, ClassVar, Literal, LiteralString, Self, Union, get_args, get_origin

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from csp_sdk.backend import CraftListRequest, SearchQuery, SearchRequest
from csp_sdk.backend.audience import StoreAudience
from csp_sdk.backend.contracts import MAX_STORE_QUERY_CHARS, MAX_URI_ITEMS, STORE_QUERY_TEXT, STORE_URI_PREFIX
from csp_sdk.backend.listing import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from csp_sdk.backend.search import MAX_QUERY_CHARS, QUERY_TEXT, query_error
from csp_sdk.errors import CspErrorCode, ErrorDetails, Resource, ResourceKind
from csp_sdk.errors._codes import ERROR_REASONS
from csp_sdk.model._metadata import CraftId, Digest, Tag, unique
from csp_sdk.model._records import FILE_PATH, LifecycleReason
from csp_sdk.model._uri_patterns import STORE_URI_PREFIX as CANONICAL_STORE_URI_PREFIX
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import (
    CRAFT_URI,
    PINNED_CRAFT_URI,
    STORE_URI,
    UNPINNED_CRAFT_URI,
    CraftUri,
    StoreUri,
    UserUri,
)
from csp_sdk.model.revision import (
    File,
    RevisionFiles,
    VerifiedRevision,
    build_revision,
    check_path,
    check_paths,
)
from csp_sdk.rpc._results import ASSET_PATH_CONSTRAINT, CRAFT_CONTROL_PATHS, StoreMetadata
from csp_sdk.rpc.search_schemas import ListCursor
from csp_sdk.rpc.wire import INLINE_ASSET_RESPONSES, AssetResponseForm, decode_content

Text = Annotated[str, Field(min_length=1)]

_PARAMETER_REASONS = ERROR_REASONS[CspErrorCode.INVALID_PARAMETER]
_SEGMENT = re.compile(r"[A-Za-z0-9_-]{1,64}")

_ERROR_TYPES = {
    "missing": "required",
    "extra_forbidden": "unknown_parameter",
    "string_type": "expected_string",
    "int_type": "expected_integer",
    "bool_type": "expected_boolean",
    "list_type": "expected_array",
    "dict_type": "expected_object",
    "model_type": "expected_object",
    "literal_error": "invalid_choice",
    "greater_than_equal": "out_of_range",
    "less_than_equal": "out_of_range",
    "too_short": "out_of_range",
    "too_long": "out_of_range",
    "string_too_short": "out_of_range",
    "string_too_long": "out_of_range",
}


def parameter_details(reason: str, parameter: str | None = None) -> ErrorDetails:
    """Refine a rejection using the shared public error contract."""
    kind = (
        ResourceKind.STORE
        if reason in ("invalid_store_uri", "backend_scope_mismatch")
        else ResourceKind.REVISION
        if reason in ("craft_uri_revision_required", "revision_not_allowed", "source_revision_required")
        else None
    )
    return ErrorDetails(reason=reason, resource=Resource(kind=kind) if kind is not None else None, parameter=parameter)


def validation_details(error: ValidationError, model: type[BaseModel]) -> ErrorDetails:
    """Map validation categories without serializing input or exception diagnostics."""
    errors = error.errors(include_input=False, include_url=False, include_context=False)
    if not errors:
        return parameter_details("invalid_value")
    priority = {"missing": 2, "extra_forbidden": 1}
    item = min(errors, key=lambda item: priority.get(item["type"], 0))
    kind = item["type"]
    reason = kind if kind in _PARAMETER_REASONS else _ERROR_TYPES.get(kind, "invalid_value")
    location = item["loc"]
    if kind in ("value_error", "string_pattern_mismatch"):
        field = location[-1] if location else ""
        reason = {
            "expected_index_digest": "invalid_digest",
            "expected_revision_digest": "invalid_digest",
            "expected_metadata_digest": "invalid_digest",
            "author": "invalid_user_uri",
            "store_uris": "duplicate_store_uris",
            "store_uri_prefix": "invalid_store_uri",
        }.get(str(field), "invalid_value")
        if location == ("metadata", "curator", "uri"):
            reason = "invalid_user_uri"
    if location == ("query", "text") and kind == "string_pattern_mismatch":
        reason = "invalid_query"
    if location == ("query",) and reason in ("invalid_query", "query_casefold_too_long"):
        location = (*location, "text")
    if location == ("cursor",) and kind != "string_type":
        reason = "invalid_cursor"
    return parameter_details(reason, parameter_pointer(model, location))


def parameter_pointer(model: type[BaseModel], location: tuple[int | str, ...]) -> str | None:
    """Identify the nearest declared field or array item in the request."""
    tokens = []
    annotation: object = model
    for token in location:
        child = _parameter_child(annotation, token)
        if child is None:
            break
        tokens.append(str(token))
        annotation = child
    return "/" + "/".join(tokens) if tokens else None


def _parameter_child(annotation: object, token: int | str) -> object | None:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _parameter_child(get_args(annotation)[0], token)
    if origin in (UnionType, Union):
        return next(
            (child for member in get_args(annotation) if (child := _parameter_child(member, token)) is not None), None
        )
    if origin is list and isinstance(token, int) and 0 <= token < 10**16:
        return get_args(annotation)[0]
    # Map keys and validator labels are not declared request fields.
    if isinstance(token, str) and isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _fields(annotation).get(token)
    return None


@cache
def _fields(model: type[BaseModel]) -> dict[str, object]:
    return {
        alias: field.annotation
        for name, field in model.model_fields.items()
        if _SEGMENT.fullmatch(alias := field.alias or name)
    }


def _invalid(reason: LiteralString) -> PydanticCustomError:
    return PydanticCustomError(reason, "Invalid parameter")


def _craft_address(value: str) -> str:
    try:
        CraftUri.parse(value)
    except (CspError, ValueError) as exc:
        raise _invalid("invalid_craft_uri") from exc
    return value


def _store_address(value: str) -> str:
    try:
        StoreUri(value)
    except (CspError, ValueError) as exc:
        raise _invalid("invalid_store_uri") from exc
    return value


def _pinned(value: str) -> str:
    if CraftUri.parse(value).digest is None:
        raise _invalid("craft_uri_revision_required")
    return value


def _unpinned(value: str) -> str:
    if CraftUri.parse(value).digest is not None:
        raise _invalid("revision_not_allowed")
    return value


def _safe_path(value: str) -> str:
    try:
        check_path(value)
    except CspError as exc:
        raise _invalid("invalid_path") from exc
    return value


_PINNED_SCHEMA = Field(json_schema_extra={"pattern": rf"^{PINNED_CRAFT_URI}(?![\s\S])"})

CraftUriText = Annotated[
    str,
    AfterValidator(_craft_address),
    Field(json_schema_extra={"pattern": rf"^{CRAFT_URI}(?![\s\S])"}),
]
PinnedCraftUriText = Annotated[CraftUriText, AfterValidator(_pinned), _PINNED_SCHEMA]
UnpinnedCraftUriText = Annotated[
    CraftUriText,
    AfterValidator(_unpinned),
    Field(json_schema_extra={"pattern": rf"^{UNPINNED_CRAFT_URI}(?![\s\S])"}),
]
StoreUriText = Annotated[
    str,
    AfterValidator(_store_address),
    Field(json_schema_extra={"pattern": rf"^{STORE_URI}(?![\s\S])"}),
]
StoreUriPrefixText = Annotated[Text, Field(pattern=re.compile(CANONICAL_STORE_URI_PREFIX))]
SafePath = Annotated[Text, AfterValidator(_safe_path), Field(json_schema_extra={"pattern": FILE_PATH})]


class _Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Empty(_Request):
    """An operation that accepts no named arguments."""


class Craft(_Request):
    craft: CraftUriText = Field(alias="craft_uri")


class Fetch(Craft):
    pass


class FetchAsset(Craft):
    craft: PinnedCraftUriText = Field(alias="craft_uri")
    path: Annotated[SafePath, Field(json_schema_extra=ASSET_PATH_CONSTRAINT)]
    accept: Annotated[
        list[AssetResponseForm], Field(min_length=1, json_schema_extra={"uniqueItems": True}), AfterValidator(unique)
    ] = list(INLINE_ASSET_RESPONSES)

    @field_validator("path")
    @classmethod
    def asset_path(cls, path: str) -> str:
        if path in CRAFT_CONTROL_PATHS:
            raise _invalid("invalid_value")
        return path


class Resolve(_Request):
    store: StoreUriText = Field(alias="store_uri")


class Whoami(_Request):
    store_uri_prefix: StoreUriPrefixText = Field(
        description="Use a prefix within the backend's registered scope.",
    )


class CraftList(Resolve):
    cursor: ListCursor | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_LIST_LIMIT)] = DEFAULT_LIST_LIMIT

    def request(self) -> CraftListRequest:
        """Translate the wire page request into the backend operation contract."""
        return CraftListRequest(StoreUri(self.store), self.cursor, self.limit)


class StoreQuery(_Request):
    text: Annotated[str, Field(min_length=1, max_length=MAX_STORE_QUERY_CHARS, pattern=re.compile(STORE_QUERY_TEXT))]


class StoreSearch(_Request):
    query: StoreQuery | None = None
    limit: Annotated[int, Field(ge=1, le=1000)] = 100
    store_uri_prefix: Annotated[Text, Field(pattern=re.compile(STORE_URI_PREFIX))] | None = None

    @model_validator(mode="before")
    @classmethod
    def omitted_not_null(cls, value: object) -> object:
        """Require an absent query to be omitted instead of null."""
        if isinstance(value, dict) and value.get("query", False) is None:
            raise ValueError("omit query instead of null")
        return value


class StoreMetadataInput(StoreMetadata):
    """Store write fields whose identity comes from the request's store_uri."""

    uri: ClassVar[str]  # type: ignore[bad-override]


class StoreSubmission(Resolve):
    metadata: StoreMetadataInput


class StoreCreate(StoreSubmission):
    audience: StoreAudience


class StoreUpdate(StoreSubmission):
    expected: Digest = Field(alias="expected_metadata_digest")


class _PublicationAsset(_Request):
    media_type: str | None = None
    executable: bool = False


def _publication_text(value: str) -> str:
    try:
        decode_content({"text": value})
    except CspError as exc:
        raise _invalid("invalid_text_encoding") from exc
    return value


PublicationText = Annotated[str, AfterValidator(_publication_text)]


class AssetText(_PublicationAsset):
    text: PublicationText


class AssetBase64(_PublicationAsset):
    base64: str

    @field_validator("base64")
    @classmethod
    def canonical(cls, value: str) -> str:
        try:
            decode_content({"base64": value})
        except CspError as exc:
            raise _invalid("invalid_base64") from exc
        return value


class SubmittedRevision(_Request):
    document: PublicationText
    assets: dict[SafePath, AssetText | AssetBase64] = Field(
        default_factory=dict,
        min_length=1,
        json_schema_extra={"propertyNames": {"allOf": [{"pattern": FILE_PATH}, {"pattern": r"^[^/]+/.+"}]}},
    )

    @field_validator("assets", mode="before")
    @classmethod
    def asset_encoding(cls, value: object) -> object:
        if isinstance(value, dict):
            for asset in value.values():
                if isinstance(asset, dict) and (("text" in asset) == ("base64" in asset)):
                    raise _invalid("content_encoding_required")
        return value

    @field_validator("assets")
    @classmethod
    def asset_paths(cls, value: dict[str, AssetText | AssetBase64]) -> dict[str, AssetText | AssetBase64]:
        try:
            check_paths([*value, *CRAFT_CONTROL_PATHS])
        except CspError as exc:
            raise _invalid("invalid_file_paths") from exc
        if any("/" not in path for path in value):
            raise _invalid("invalid_path")
        return value

    def build(self) -> VerifiedRevision:
        """Build a verified revision from the Craft document and submitted assets."""
        document = File(CRAFT_DOCUMENT_FILENAME, decode_content({"text": self.document}))
        assets = (
            File(path, decode_content(asset.model_dump(include={"text", "base64"})), asset.executable)
            for path, asset in self.assets.items()
        )
        return build_revision(
            RevisionFiles((document, *assets)),
            media_types={
                CRAFT_DOCUMENT_FILENAME: "text/markdown",
                **{
                    path: asset.media_type if asset.media_type is not None else "application/octet-stream"
                    for path, asset in self.assets.items()
                },
            },
        )


class Publish(Craft):
    craft: UnpinnedCraftUriText = Field(alias="craft_uri")
    revision: SubmittedRevision
    expected_revision_digest: Digest | None = None
    source_craft_uri: Annotated[CraftUriText, _PINNED_SCHEMA] | None = None

    @field_validator("source_craft_uri")
    @classmethod
    def source_revision(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            source = CraftUri.parse(value)
            if source.digest is None:
                raise _invalid("source_revision_required")
            if target_value := info.data.get("craft"):
                target = CraftUri.parse(target_value)
                if source.id != target.id:
                    raise _invalid("source_identity_mismatch")
                if source.store == target.store:
                    raise _invalid("source_store_mismatch")
        return value


class Update(Publish):
    expected_index_digest: Digest = Field(alias="expected_index_digest")


class ConditionalCraft(Craft):
    expected_index_digest: Digest = Field(alias="expected_index_digest")


class LifecycleRequest(ConditionalCraft):
    reason: LifecycleReason


class LifecycleMutation(LifecycleRequest):
    replaced_by: (
        Annotated[
            list[CraftUriText], Field(min_length=1, json_schema_extra={"uniqueItems": True}), AfterValidator(unique)
        ]
        | None
    ) = None


class Deprecate(LifecycleMutation):
    craft: UnpinnedCraftUriText = Field(alias="craft_uri")


class Revoke(LifecycleMutation):
    craft: PinnedCraftUriText = Field(alias="craft_uri")


class Undeprecate(LifecycleRequest):
    craft: UnpinnedCraftUriText = Field(alias="craft_uri")


class Unrevoke(LifecycleRequest):
    craft: PinnedCraftUriText = Field(alias="craft_uri")


class DeletionMutation(ConditionalCraft):
    reason: LifecycleReason | None = None


class Delete(DeletionMutation):
    craft: UnpinnedCraftUriText = Field(alias="craft_uri")


class DeleteRevision(DeletionMutation):
    craft: PinnedCraftUriText = Field(alias="craft_uri")


class Filters(_Request):
    id: CraftId | None = None
    author: UserUri | None = None
    kind: Text | None = None
    tag: Tag | None = None


class Query(_Request):
    text: Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARS, json_schema_extra={"pattern": QUERY_TEXT})]
    match: Literal["keywords", "phrase"] = "keywords"
    case_sensitive: bool = Field(default=False, alias="case_sensitive")

    @model_validator(mode="after")
    def valid_query(self) -> Self:
        if reason := query_error(self.text, case_sensitive=self.case_sensitive, match=self.match):
            raise _invalid(reason)
        return self


class Search(_Request):
    stores: (
        Annotated[
            list[StoreUriText],
            Field(min_length=1, max_length=MAX_URI_ITEMS, json_schema_extra={"uniqueItems": True}),
            AfterValidator(unique),
        ]
        | None
    ) = Field(default=None, alias="store_uris")
    query: Query | None = None
    target: Literal["all", "metadata", "content"] = "metadata"
    filters: Filters = Field(default_factory=Filters)
    limit: Annotated[int, Field(ge=1, le=1000)] = 100

    @model_validator(mode="before")
    @classmethod
    def omitted_not_null(cls, value: object) -> object:
        """Require optional search options to be omitted instead of null."""
        if isinstance(value, dict) and any(value.get(key, False) is None for key in ("query", "store_uris")):
            raise ValueError("omit optional search options instead of null")
        return value

    def request(self) -> SearchRequest:
        """Translate an exact filter request into the backend operation contract."""
        filters = self.filters
        return SearchRequest(
            stores=tuple(StoreUri(store) for store in self.stores) if self.stores else None,
            query=SearchQuery(self.query.text, self.query.match, self.query.case_sensitive) if self.query else None,
            target=self.target,
            author=filters.author,
            kind=filters.kind,
            tag=filters.tag,
            limit=self.limit,
            craft_id=filters.id,
        )


class MetadataSearch(Search):
    """Search for a backend whose search covers metadata only."""

    target: Literal["metadata"] = "metadata"  # type: ignore[bad-override-mutable-attribute]
