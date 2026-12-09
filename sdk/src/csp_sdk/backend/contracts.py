"""Backend v0.1 contracts. Unsupported concerns are absent dependencies."""

import re
from dataclasses import dataclass, field
from functools import cached_property
from urllib.parse import unquote_to_bytes, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationError,
    field_serializer,
    field_validator,
    model_serializer,
)
from pydantic.alias_generators import to_snake

from csp_sdk.backend.audience import StoreAudience
from csp_sdk.errors import InvalidParameterError
from csp_sdk.model import CraftIndex, CraftTombstone
from csp_sdk.model._file_uri import HOST
from csp_sdk.model._records import LifecycleReason
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.documents import MAX_FILE_BYTES
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import DIGEST, SEGMENT, STORE_URI, CraftUri, StoreUri, normalize_uri_scheme
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, CraftContent, RevisionFiles, check_path
from csp_sdk.model.store import store_metadata_digest, store_metadata_uri

MAX_SEARCH_LIMIT = 1000
MAX_URI_ITEMS = 1000
MAX_STORE_SEARCH_LIMIT = 1000
MAX_STORE_QUERY_CHARS = 256
STORE_QUERY_TEXT = r"^(?=.*\S)[^\n\r\x00]+(?![\s\S])"
ASCII_SPACE, ASCII_DELETE = 32, 127
BROWSER_URL = r"^(?:https://[^/?#@\\\s]+(?:[/?#][^\\\s]*)?|file:///[^?#\\\s]*)(?![\s\S])"
STORE_URI_PREFIX = (
    rf"^(?:[cC][sS][pP]\+[fF][iI][lL][eE]:///(?:{SEGMENT})?(?:/(?:{SEGMENT})?)*|"
    rf"[cC][sS][pP]\+[hH][tT][tT][pP][sS]://(?=[^/:]){HOST}(?::[0-9]+)?(?:/{SEGMENT})*/?|"
    rf"[cC][sS][pP]\+[A-Za-z][A-Za-z0-9+.-]*://(?:{SEGMENT}(?:/{SEGMENT})*/?)?)(?![\s\S])"
)


@dataclass(frozen=True)
class StoreSearchQuery:
    """Plain search text whose matching semantics belong to the backend."""

    text: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.text, str)
            or not 1 <= len(self.text) <= MAX_STORE_QUERY_CHARS
            or re.fullmatch(STORE_QUERY_TEXT, self.text) is None
        ):
            raise InvalidParameterError("store query must be nonblank single-line text of at most 256 characters")


@dataclass(frozen=True)
class StoreSearchRequest:
    """A bounded metadata search or candidate listing from one registered backend."""

    limit: int = 100
    store_uri_prefix: str | None = None
    query: StoreSearchQuery | None = None

    def __post_init__(self) -> None:
        if self.query is not None and not isinstance(self.query, StoreSearchQuery):
            raise InvalidParameterError("expected a store search query")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_STORE_SEARCH_LIMIT:
            raise InvalidParameterError("store search limit must be an integer from 1 to 1000")
        if self.store_uri_prefix is not None and (
            not isinstance(self.store_uri_prefix, str) or re.fullmatch(STORE_URI_PREFIX, self.store_uri_prefix) is None
        ):
            raise InvalidParameterError("expected a URI prefix without a query or fragment")
        if self.store_uri_prefix is not None:
            object.__setattr__(self, "store_uri_prefix", normalize_uri_scheme(self.store_uri_prefix))


@dataclass(frozen=True)
class LifecycleChange:
    """A requested lifecycle change whose event time is assigned by the backend."""

    reason: str
    replaced_by: tuple[CraftUri, ...] = ()

    def document(self) -> dict:
        """Return the caller-supplied lifecycle fields."""
        result: dict[str, object] = {"reason": self.reason}
        if self.replaced_by:
            result["replaced_by"] = [str(uri) for uri in self.replaced_by]
        return result


_lifecycle_reason = TypeAdapter(LifecycleReason)


@dataclass(frozen=True)
class LifecycleClear:
    """A request to remove deprecation or revocation from a Craft index."""

    reason: str

    def __post_init__(self) -> None:
        try:
            _lifecycle_reason.validate_python(self.reason, strict=True)
        except (InvalidDataError, ValidationError) as exc:
            raise InvalidParameterError("clearing lifecycle state requires a valid reason") from exc

    def document(self) -> dict:
        """Return the caller-supplied lifecycle fields."""
        return {"reason": self.reason}


@dataclass(frozen=True)
class FileLink:
    """A temporary file download capability whose bytes still require verification."""

    path: str
    url: str = field(repr=False)
    craft_uri: CraftUri
    size: int

    def __post_init__(self) -> None:
        check_path(self.path)
        if self.craft_uri.digest is None:
            raise InvalidDataError("craft_uri", "file links require a pinned revision")
        if type(self.size) is not int or not 0 <= self.size <= MAX_FILE_BYTES:
            raise InvalidDataError("size", "invalid file byte size")
        if self.path in {CRAFT_MANIFEST_FILENAME, CRAFT_DOCUMENT_FILENAME, CRAFT_INDEX_FILENAME}:
            raise InvalidDataError("url", "control documents must be inline")
        try:
            address = urlsplit(self.url)
            port = address.port
            local = self.url.startswith("file:///")
            if (
                not (local or self.url.startswith("https://"))
                or (not local and not address.hostname)
                or address.username is not None
                or address.password is not None
                or address.fragment
                or "#" in self.url
                or "\\" in self.url
                or any(ord(char) <= ASCII_SPACE or ord(char) >= ASCII_DELETE for char in self.url)
                or port == 0
            ):
                raise ValueError("invalid download address")
            if local:
                if (
                    self.craft_uri.store.scheme != "csp+file"
                    or address.netloc
                    or "?" in self.url
                    or str(StoreUri("csp+" + self.url)) != "csp+" + self.url
                    or "%2F" in self.url
                    or "%00" in self.url
                ):
                    raise ValueError("invalid local download address")
                decoded = unquote_to_bytes(address.path).decode("utf-8", errors="surrogateescape")
                if (
                    any(part in {"", ".", ".."} for part in decoded.removeprefix("/").split("/"))
                    or "\\" in decoded
                    or any(char < " " or char == "\x7f" for char in decoded)
                ):
                    raise ValueError("invalid local download path")
        except (CspError, ValueError) as exc:
            raise InvalidDataError(
                "url", "expected an HTTPS or canonical local file URL without userinfo or fragment"
            ) from exc


@dataclass(frozen=True)
class FetchResult:
    """Publication, manifest and entrypoint bytes awaiting consumer validation."""

    uri: CraftUri
    index: CraftIndex
    files: RevisionFiles
    browser_url: str | None = None


@dataclass(frozen=True)
class FetchContentResult:
    """Backend-verified content projections and current publication state."""

    uri: CraftUri
    index: CraftIndex
    content: CraftContent
    browser_url: str | None = None


@dataclass(frozen=True)
class DeletionChange:
    """A requested deletion whose event time is assigned by the backend."""

    reason: str | None = None

    def document(self) -> dict:
        """Return the caller-supplied deletion fields."""
        return {} if self.reason is None else {"reason": self.reason}


@dataclass(frozen=True)
class DeleteResult:
    """Committed index of the deleted Craft."""

    uri: CraftUri
    index: CraftTombstone


@dataclass(frozen=True)
class MutationResult:
    """Committed index and selected revision."""

    uri: CraftUri
    revision: str
    index: CraftIndex
    browser_url: str | None = None


@dataclass(frozen=True)
class RevisionDeleteResult:
    """Committed index with the revision marked deleted."""

    uri: CraftUri
    index: CraftIndex


class StoreCreateResult(BaseModel):
    """Created store identity, committed metadata digest and audience scope."""

    model_config = ConfigDict(alias_generator=to_snake, frozen=True, extra="forbid", strict=True, populate_by_name=True)

    store_uri: StoreUri = Field(alias="store_uri", json_schema_extra={"pattern": rf"^{STORE_URI}(?![\s\S])"})
    store_metadata_digest: str = Field(pattern=re.compile(rf"^{DIGEST}(?![\s\S])"))
    store_audience: StoreAudience
    browser_url: str | None = None

    @field_validator("store_uri", mode="before", json_schema_input_type=str)
    @classmethod
    def _parse_store_uri(cls, value: object) -> StoreUri:
        if isinstance(value, StoreUri):
            return value
        if not isinstance(value, str):
            raise ValueError("store_uri must be a StoreUri or URI string")  # noqa: TRY004 - Pydantic catches ValueError.
        try:
            return StoreUri(value)
        except CspError as exc:
            raise ValueError(str(exc)) from exc

    @field_serializer("store_uri")
    def _serialize_store_uri(self, value: StoreUri) -> str:
        return str(value)

    @model_serializer(mode="wrap")
    def _serialize(self, serialize: SerializerFunctionWrapHandler) -> dict:
        result = serialize(self)
        if self.browser_url is None:
            result.pop("browser_url", None)
        return result


@dataclass(frozen=True)
class ResolveResult:
    """Canonical store metadata and its current audience scope."""

    store_metadata: bytes
    store_audience: StoreAudience | None = None
    browser_url: str | None = None

    @cached_property
    def store_uri(self) -> StoreUri:
        """Read the canonical URI carried by the validated store metadata."""
        return store_metadata_uri(self.store_metadata)

    @property
    def store_metadata_digest(self) -> str:
        """Identify the metadata values independently of document formatting."""
        return store_metadata_digest(self.store_metadata)


def validate_browser_url(value: object, store: StoreUri) -> str | None:
    """Validate a presentation link without fetching it or granting access."""
    if value is None:
        return None
    try:
        if not isinstance(value, str) or re.fullmatch(BROWSER_URL, value) is None:
            raise ValueError("invalid browser URL")
        address = urlsplit(value)
        if (
            address.username is not None
            or address.password is not None
            or address.port == 0
            or any(ord(char) <= ASCII_SPACE or ord(char) >= ASCII_DELETE for char in value)
            or re.search(r"%(?![0-9A-Fa-f]{2})", value)
        ):
            raise ValueError("invalid browser URL")
        if address.scheme == "file":
            canonical = str(StoreUri("csp+" + value))
            root = str(store).rstrip("/")
            if (
                store.scheme != "csp+file"
                or canonical != "csp+" + value
                or not canonical.startswith(root + "/")
                or any(
                    part in {".", ".."}
                    for part in unquote_to_bytes(address.path).decode("utf-8", errors="surrogateescape").split("/")
                )
                or re.search(r"%(?:2f|00)", value, re.IGNORECASE)
            ):
                raise ValueError("file browser URL must remain within its local store")
        elif not address.hostname:
            raise ValueError("browser URL requires a host")
    except (CspError, UnicodeError, ValueError) as exc:
        raise InvalidDataError("browser_url", "expected an HTTPS or store-local canonical file URL") from exc
    return value
