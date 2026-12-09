"""Serialization of business results at the JSON-RPC boundary."""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, WithJsonSchema, model_validator

from csp_sdk.backend import (
    FetchContentResult,
    FetchResult,
    FileLink,
    ResolveResult,
    SearchResult,
    StoreCreateResult,
)
from csp_sdk.backend.audience import StoreAudience
from csp_sdk.backend.contracts import MAX_FILE_BYTES, validate_browser_url
from csp_sdk.backend.listing import CraftListPage
from csp_sdk.backend.operations import FileLinkProvider
from csp_sdk.backend.search import MAX_EXCERPT_CHARS, MAX_STORE_MATCH_FIELD_CHARS
from csp_sdk.errors import ErrorReason, InvalidParameterError, InvalidStoredDataError
from csp_sdk.model._metadata import (
    Digest,
    Metadata,
    Schema,
    StoreUriText,
)
from csp_sdk.model._records import IndexSchema, ManifestSchema, TombstoneSchema
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, UserUri, exact_store
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, check_path
from csp_sdk.model.store import _Store
from csp_sdk.rpc.search_codec import encode_result
from csp_sdk.rpc.search_schemas import LIST, RESULT, BrowserUrlResult, RevisionReference
from csp_sdk.rpc.wire import (
    decode_resolve,
    encode_binary,
    encode_resolve,
    inline_text,
    project_fetch,
)

if TYPE_CHECKING:
    from csp_sdk.rpc._requests import FetchAsset

Discovery = Annotated[
    dict,
    WithJsonSchema({"$ref": "https://raw.githubusercontent.com/open-rpc/spec/v1.4.1/spec/1.4/schema.json"}),
]


class StoreMetadata(_Store):
    """RPC metadata projection. Pydantic ClassVar omits the inherited document version."""

    csp_spec: ClassVar[str]  # type: ignore[bad-override]


CRAFT_CONTROL_PATHS = (CRAFT_DOCUMENT_FILENAME, CRAFT_MANIFEST_FILENAME)
ASSET_PATH_CONSTRAINT = {"not": {"enum": [*CRAFT_CONTROL_PATHS, CRAFT_INDEX_FILENAME]}}


class FetchedAsset(Schema):
    size: Annotated[int, Field(ge=0, le=MAX_FILE_BYTES)]


class FetchedText(FetchedAsset):
    text: str


class FetchedBase64(FetchedAsset):
    base64: str


class FetchedUrl(FetchedAsset):
    url: Annotated[
        str, Field(pattern=re.compile(r"^(?:https://[^/?#@\s]+(?:[/?][^#\s]*)?|file:///[^?#\s]*)(?![\s\S])"))
    ]


class FetchAssetResult(Schema):
    asset: FetchedText | FetchedBase64 | FetchedUrl


class Content(Schema):
    text: str


class FetchedRevision(RevisionReference):
    manifest: ManifestSchema
    metadata: Metadata
    content: Content


class FetchedCraft(BrowserUrlResult):
    revision: FetchedRevision
    index: IndexSchema
    index_digest: Digest = Field(alias="index_digest")


class Fetch(Schema):
    craft: FetchedCraft


class MutatedCraft(Schema):
    index: IndexSchema
    index_digest: Digest = Field(alias="index_digest")


class Mutation(Schema):
    craft: MutatedCraft


class PublishedCraft(MutatedCraft, BrowserUrlResult):
    pass


class Publication(Schema):
    craft: PublishedCraft


class DeletedCraft(Schema):
    tombstone: TombstoneSchema


class Deletion(Schema):
    craft: DeletedCraft


class ResolvedStore(BrowserUrlResult):
    metadata: StoreMetadata
    metadata_digest: Digest
    audience: StoreAudience | None = None


class Resolve(Schema):
    store: ResolvedStore


class StoreMatch(Schema):
    field: Annotated[str, Field(min_length=1, max_length=MAX_STORE_MATCH_FIELD_CHARS, pattern=r"\S")]
    text: Annotated[str, Field(min_length=1, max_length=MAX_EXCERPT_CHARS, pattern=r"\S")]


class StoreCandidate(BrowserUrlResult):
    uri: StoreUriText


class StoreHit(Schema):
    store: StoreCandidate
    match: StoreMatch | None = None

    @model_validator(mode="before")
    @classmethod
    def omit_absent_match(cls, value: object) -> object:
        if isinstance(value, dict) and "match" in value and value["match"] is None:
            raise ValueError("omit absent match")
        return value


class StoreSearch(Schema):
    hits: Annotated[list[StoreHit], Field(max_length=1000, json_schema_extra={"uniqueItems": True})]


class StoreMetadataAcknowledgement(Schema):
    metadata_digest: Digest


class CreatedStore(StoreMetadataAcknowledgement, BrowserUrlResult):
    uri: StoreUriText
    audience: StoreAudience


class StoreCreate(Schema):
    store: CreatedStore


class StoreUpdate(Schema):
    store: StoreMetadataAcknowledgement


def decode_store_create(value: object) -> StoreCreateResult:
    """Decode the wire acknowledgement into the SDK's created store result."""
    store = StoreCreate.model_validate(value).store
    uri = StoreUri(store.uri)
    return StoreCreateResult(
        store_uri=uri,
        store_metadata_digest=store.metadata_digest,
        store_audience=store.audience,
        browser_url=validate_browser_url(store.browser_url, uri),
    )


def decode_store_update(value: object) -> str:
    """Return the committed digest from a validated acknowledgement."""
    return StoreUpdate.model_validate(value).store.metadata_digest


class CallerIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_uri: UserUri | None


WHOAMI = TypeAdapter(CallerIdentity)


DISCOVERY = TypeAdapter(Discovery)
FETCH = TypeAdapter(Fetch)
FETCH_ASSET = TypeAdapter(FetchAssetResult)
RESOLVE = TypeAdapter(Resolve)
MUTATION = TypeAdapter(Mutation)
PUBLICATION = TypeAdapter(Publication)
DELETION = TypeAdapter(Deletion)
SEARCH = RESULT
CRAFT_LIST = LIST
STORE_SEARCH = TypeAdapter(StoreSearch)
STORE_CREATE = TypeAdapter(StoreCreate)
STORE_UPDATE = TypeAdapter(StoreUpdate)


def fetch(
    result: FetchResult | FetchContentResult, uri: CraftUri, *, store_identity: StoreIdentity = exact_store
) -> dict:
    """Serialize verified revision content and current store publication state."""
    return project_fetch(result, uri, store_identity=store_identity)


def fetch_asset(
    file: File,
    uri: CraftUri,
    request: "FetchAsset",
    *,
    file_link: FileLinkProvider | None,
    fallback_link: Callable[[], FileLink | None] | None,
) -> dict:
    path, accept = request.path, request.accept
    check_path(file.path)
    if file.path != path or type(file.executable) is not bool or type(file.content) is not bytes:
        raise ValueError("file response differs from the requested file")
    text = inline_text(file.path, file.content) if "text" in accept else None
    allow_small = text is None and "base64" not in accept
    link = file_link(uri, file, allow_small=allow_small) if file_link is not None else None
    if link is None and allow_small and fallback_link is not None:
        link = fallback_link()
    if link is not None:
        if link.size != len(file.content):
            raise InvalidStoredDataError("download file differs from request")
        return fetch_asset_link(link, path, uri)
    if text is not None:
        return {"asset": {"size": len(file.content), "text": text}}
    if "base64" in accept:
        return {"asset": {"size": len(file.content), **encode_binary(file.content)}}
    raise InvalidParameterError(
        "the file cannot be returned in any accepted response form",
        reason=ErrorReason.RESPONSE_FORM_UNAVAILABLE,
        parameter="/accept",
    )


def fetch_asset_link(link: FileLink, path: str, uri: CraftUri) -> dict:
    """Encode a link only for the exact pinned file the caller requested."""
    if link.path != path or link.craft_uri != uri:
        raise InvalidStoredDataError("download file differs from request")
    return {"asset": {"size": link.size, "url": link.url}}


def resolve(result: ResolveResult) -> dict:
    """Validate and encode canonical store metadata and its digest."""
    value = encode_resolve(result)
    decode_resolve(value)
    return value


def search(result: SearchResult, *, strict: bool = False) -> dict:
    """Validate and encode the bounded search result."""
    return encode_result(result, strict=strict)


def craft_list(page: CraftListPage) -> dict:
    """Encode Craft entries and the continuation when present."""
    result: dict = {"crafts": [entry.document() for entry in page.crafts]}
    if page.next_cursor is not None:
        result["next_cursor"] = page.next_cursor
    return result
