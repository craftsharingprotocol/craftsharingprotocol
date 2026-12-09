"""Bounded craft-search business objects, independent of storage and transport."""

import re
from bisect import insort
from dataclasses import dataclass, field, replace
from typing import Literal, Self

from csp_sdk.backend.contracts import MAX_SEARCH_LIMIT, MAX_URI_ITEMS
from csp_sdk.backend.model_errors import stored
from csp_sdk.errors import (
    CspErrorCode,
    ErrorDetails,
    ErrorReason,
    InvalidParameterError,
    OperationError,
    ResourceKind,
    UnauthenticatedError,
    UnsupportedSchemeError,
)
from csp_sdk.errors._codes import SEARCH_FAILURES
from csp_sdk.model._metadata import Tag, validate_tag
from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.documents import load
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, craft_id, craft_identity, exact_store

MAX_QUERY_CHARS = 1024
MAX_MATCHES = 3
MAX_EXCERPT_CHARS = 2048
MAX_STORE_MATCH_FIELD_CHARS = 256
MAX_TEXT_BYTES = 1_048_576
ContentSkipReason = Literal["unsupported_media_type", "invalid_utf8", "file_too_large"]
QUERY_TEXT = r"^[^\n\r\x00]+(?![\s\S])"
SEARCH_METADATA_FIELDS = ("name", "description", "applicability_contexts", "tags")
_RANK_TOKENS = re.compile(r"[^\W_]+")


def query_error(
    text: str, *, case_sensitive: bool, match: str = "keywords"
) -> Literal["invalid_query", "query_casefold_too_long"] | None:
    """Validate query text and Unicode folding bounds for the selected matching rule."""
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_QUERY_CHARS or re.fullmatch(QUERY_TEXT, text) is None:
        return "invalid_query"
    if match == "keywords" and not text.split():
        return "invalid_query"
    if not case_sensitive and len(text.casefold()) > MAX_QUERY_CHARS:
        return "query_casefold_too_long"
    return None


@dataclass(frozen=True)
class SearchQuery:
    """Single-line keywords or an exact phrase with Unicode case folding."""

    text: str
    match: Literal["keywords", "phrase"] = "keywords"
    case_sensitive: bool = False

    def __post_init__(self) -> None:
        if (
            query_error(self.text, case_sensitive=self.case_sensitive, match=self.match) is not None
            or self.match not in ("keywords", "phrase")
            or type(self.case_sensitive) is not bool
        ):
            raise InvalidParameterError("expected bounded single-line keywords or a phrase query")

    def terms(self) -> tuple[str, ...]:
        """Return literal alternatives without interpreting search syntax."""
        text = self.text if self.case_sensitive else self.text.casefold()
        return tuple(dict.fromkeys(text.split())) if self.match == "keywords" else (text,)


@dataclass(frozen=True)
class SearchRequest:
    """Independent search scope and exact filters; an absent query browses."""

    stores: tuple[StoreUri, ...] | None = None
    query: SearchQuery | None = None
    target: Literal["all", "metadata", "content"] = "metadata"
    author: str | None = None
    kind: str | None = None
    tag: Tag | None = None
    limit: int = 100
    craft_id: str | None = None

    def __post_init__(self) -> None:
        if (
            type(self.limit) is not int
            or not 1 <= self.limit <= MAX_SEARCH_LIMIT
            or self.target not in ("all", "metadata", "content")
            or (self.query is not None and not isinstance(self.query, SearchQuery))
            or (
                self.stores is not None
                and (
                    not isinstance(self.stores, tuple)
                    or not 1 <= len(self.stores) <= MAX_URI_ITEMS
                    or not all(isinstance(store, StoreUri) for store in self.stores)
                    or len(set(self.stores)) != len(self.stores)
                )
            )
            or any(
                value is not None and (not isinstance(value, str) or not value) for value in (self.author, self.kind)
            )
        ):
            raise InvalidParameterError("invalid search scope, query, filters, target or limit")
        if self.craft_id is not None:
            try:
                craft_id(self.craft_id)
            except InvalidDataError as exc:
                raise InvalidParameterError("invalid Craft ID filter", reason=ErrorReason.INVALID_VALUE) from exc
        if self.tag is not None:
            try:
                validate_tag(self.tag)
            except InvalidDataError as exc:
                raise InvalidParameterError("invalid tag filter", reason=ErrorReason.INVALID_VALUE) from exc


@dataclass(frozen=True)
class MetadataMatch:
    """A bounded preview of a matching metadata value."""

    field: str
    text: str


@dataclass(frozen=True)
class StoreSearchHit:
    """A candidate store location with optional browser URL and match evidence."""

    store_uri: StoreUri
    match: MetadataMatch | None = None
    browser_url: str | None = None


@dataclass(frozen=True)
class ContentMatch:
    """A bounded content preview and its inclusive source line range."""

    path: str
    start_line: int
    end_line: int
    text: str


@dataclass(frozen=True)
class SearchHit:
    """A search summary and evidence from that summary's selected revision."""

    craft: SearchEntry
    matches: tuple[MetadataMatch | ContentMatch, ...] = ()
    matches_truncated: bool = False
    browser_url: str | None = None


def search_order(
    hit: SearchHit, *, query: SearchQuery | None = None, store_identity: StoreIdentity = exact_store
) -> tuple[bool, int, int, int, str]:
    """Order active hits by metadata coverage, exact name, name/tag coverage and URI."""
    data = load(hit.craft.raw, "catalog entry")
    coverage = exact_name = preferred = 0
    if query is not None:

        def normalize(text: str) -> str:
            return text if query.case_sensitive else text.casefold()

        terms = set(_RANK_TOKENS.findall(normalize(query.text)))
        metadata: set[str] = set()
        curated: set[str] = set()
        for field in SEARCH_METADATA_FIELDS:
            values = hit.craft.name if field == "name" else (data.get(field) or ())
            for value in (values,) if isinstance(values, str) else values:
                tokens = set(_RANK_TOKENS.findall(normalize(value)))
                metadata.update(tokens)
                if field in {"name", "tags"}:
                    curated.update(tokens)
        coverage = len(terms & metadata)
        exact_name = int(normalize(query.text) == normalize(hit.craft.name))
        preferred = len(terms & curated)
    return (
        data.get("deprecated") is True,
        -coverage,
        -exact_name,
        -preferred,
        str(craft_identity(hit.craft.uri, store_identity)),
    )


@dataclass(frozen=True)
class SkippedContent:
    """A payload file excluded from examination at a pinned revision."""

    uri: CraftUri
    path: str
    reason: ContentSkipReason


@dataclass(frozen=True)
class ResultLimit:
    """Matching crafts omitted by the request's result bound."""

    reason: Literal["result_limit"] = "result_limit"


@dataclass(frozen=True)
class SearchFailure:
    """A store or backend-wide failure that did not stop the search, with its bounded error details."""

    code: CspErrorCode
    store: StoreUri | None = None
    details: ErrorDetails = field(default_factory=ErrorDetails, hash=False)

    @classmethod
    def from_error(cls, error: CspError | OperationError, store: StoreUri | None = None) -> Self:
        """Keep a store failure's details; invalid requests and authentication failures stop the search."""
        if isinstance(error, CspError):
            if not isinstance(error, (InvalidDataError, IntegrityError)):
                return cls(CspErrorCode.UNAVAILABLE, store)
            error = stored(error)
        if isinstance(error, (InvalidParameterError, UnsupportedSchemeError, UnauthenticatedError)):
            raise error
        resource = error.details.resource
        if error.code not in SEARCH_FAILURES or (
            error.code == CspErrorCode.NOT_FOUND and (resource is None or resource.kind != ResourceKind.STORE)
        ):
            return cls.unavailable(store, error.details)
        return cls(error.code, store, error.details.model_copy())

    @classmethod
    def unavailable(cls, store: StoreUri | None, details: ErrorDetails) -> Self:
        """Report a failure whose code a search cannot carry, keeping its location and backend facts."""
        kept = ErrorDetails(resource=details.resource, retry_after=details.retry_after, backend=details.backend)
        return cls(CspErrorCode.UNAVAILABLE, store, kept)

    def backend_wide(self) -> Self:
        """Restate this failure for a whole backend, which a search reports as unavailable."""
        return (
            replace(self, store=None) if self.code == CspErrorCode.UNAVAILABLE else self.unavailable(None, self.details)
        )

    @property
    def error(self) -> OperationError:
        """Rebuild the failure as an operation error for presentation."""
        return OperationError.from_code(self.code, "store search failed", details=self.details)


@dataclass(frozen=True)
class SearchResult:
    """A bounded selection with file omissions, result limits and store failures."""

    hits: tuple[SearchHit, ...] = ()
    skipped: tuple[ResultLimit | SkippedContent, ...] = ()
    errors: tuple[SearchFailure, ...] = ()


class SearchAccumulator:
    """Bound and order search hits while retaining omissions from the complete scope."""

    def __init__(
        self, limit: int, *, query: SearchQuery | None = None, store_identity: StoreIdentity = exact_store
    ) -> None:
        if type(limit) is not int or not 1 <= limit <= MAX_SEARCH_LIMIT:
            raise InvalidParameterError("invalid search result limit")
        if query is not None and not isinstance(query, SearchQuery):
            raise InvalidParameterError("invalid search query")
        self._limit = limit
        self._query = query
        self._store_identity = store_identity
        self._hits: list[tuple[tuple[bool, int, int, int, str], SearchHit]] = []
        self._skipped: list[SkippedContent] = []
        self._truncated = False

    @property
    def limit(self) -> int:
        """Return the selection bound shared by mergeable scopes."""
        return self._limit

    def add(self, hit: SearchHit | None, skipped: tuple[SkippedContent, ...] = ()) -> None:
        """Retain a candidate and file omissions, including scans without a match."""
        self._skipped.extend(skipped)
        if hit is None:
            return
        identity = str(craft_identity(hit.craft.uri, self._store_identity))
        if any(order[-1] == identity for order, _ in self._hits):
            return
        order = search_order(hit, query=self._query, store_identity=self._store_identity)
        insort(self._hits, (order, hit), key=lambda candidate: candidate[0])
        if len(self._hits) > self._limit:
            self._truncated = True
            self._hits.pop()

    def merge(self, other: "SearchAccumulator") -> None:
        """Merge an authorized scope with the same limit, preserving its truncation."""
        if other.limit != self._limit:
            raise InvalidParameterError("search accumulators require the same result limit")
        if other._query != self._query:  # noqa: SLF001
            raise InvalidParameterError("search accumulators require the same query")
        if other._store_identity != self._store_identity:  # noqa: SLF001
            raise InvalidParameterError("search accumulators require the same store identity policy")
        self._merge_result(other.result(), {order[-1]: order for order, _ in other._hits})  # noqa: SLF001

    def merge_result(self, fragment: SearchResult) -> None:
        """Combine an independently bounded result while retaining its omissions."""
        self._merge_result(fragment, {})

    def _merge_result(self, fragment: SearchResult, orders: dict[str, tuple[bool, int, int, int, str]]) -> None:
        candidates = {order[-1]: (order, hit) for order, hit in self._hits}
        for hit in fragment.hits:
            identity = str(craft_identity(hit.craft.uri, self._store_identity))
            if identity not in candidates:
                order = orders.get(identity)
                if order is None:
                    order = search_order(hit, query=self._query, store_identity=self._store_identity)
                candidates[identity] = order, hit
        self._hits = sorted(candidates.values(), key=lambda candidate: candidate[0])[: self._limit]
        self._skipped.extend(item for item in fragment.skipped if isinstance(item, SkippedContent))
        self._truncated |= len(candidates) > self._limit or any(
            isinstance(item, ResultLimit) for item in fragment.skipped
        )

    def result(self, errors: tuple[SearchFailure, ...] = ()) -> SearchResult:
        """Return an immutable selection with one marker for all omitted hits."""
        return SearchResult(
            hits=tuple(hit for _, hit in self._hits),
            skipped=((ResultLimit(),) if self._truncated else ()) + tuple(self._skipped),
            errors=errors,
        )
