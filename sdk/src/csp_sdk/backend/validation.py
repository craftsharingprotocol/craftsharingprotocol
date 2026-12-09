"""Portable validation of backend results against requested resources and scope."""

from itertools import pairwise

from csp_sdk.backend.addressing import BackendAddressing
from csp_sdk.backend.contracts import (
    MAX_SEARCH_LIMIT,
    FetchContentResult,
    FetchResult,
    StoreSearchRequest,
    validate_browser_url,
)
from csp_sdk.backend.search import (
    MAX_EXCERPT_CHARS,
    MAX_MATCHES,
    MAX_STORE_MATCH_FIELD_CHARS,
    SEARCH_FAILURES,
    ContentMatch,
    MetadataMatch,
    ResultLimit,
    SearchFailure,
    SearchHit,
    SearchRequest,
    SearchResult,
    SkippedContent,
    StoreSearchHit,
    search_order,
)
from csp_sdk.errors import CspErrorCode, ErrorDetails, OperationError
from csp_sdk.model import CraftIndex, parse_index
from csp_sdk.model.catalog import SearchEntry, parse_search_summary
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, craft_identity, exact_store
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    CraftContent,
    VerifiedContent,
    VerifiedRevision,
    check_path,
    inspect_manifest,
    parse_content,
    parse_manifest,
    verify_content,
)


def _stored_identity(identity: StoreIdentity) -> StoreIdentity:
    def key(store: StoreUri) -> StoreUri:
        try:
            return identity(store)
        except (CspError, OperationError, ValueError) as exc:
            raise InvalidDataError("result", "stored location is invalid") from exc

    return key


def validate_fetch_result(
    uri: CraftUri, result: FetchResult, *, store_identity: StoreIdentity = exact_store
) -> tuple[CraftIndex, VerifiedRevision]:
    """Verify retrieval identity, store binding, publication and exact revision bytes."""
    index, content = validate_content_result(uri, result, store_identity=store_identity)
    manifest = inspect_manifest(content.files.get(CRAFT_MANIFEST_FILENAME), content.digest)
    if {file.path for file in content.files.files} != {*manifest.files, CRAFT_MANIFEST_FILENAME}:
        raise IntegrityError(
            CRAFT_MANIFEST_FILENAME, "complete path set must match manifest exactly", code="membership_mismatch"
        )
    return index, VerifiedRevision(content.digest, content.files, content.metadata)


def validate_content_result(
    uri: CraftUri, result: FetchResult, *, store_identity: StoreIdentity = exact_store
) -> tuple[CraftIndex, VerifiedContent]:
    """Verify publication, the entrypoint and every supplied file without requiring attachments."""
    expected = craft_identity(uri, store_identity)
    validate_browser_url(result.browser_url, uri.store)
    if craft_identity(result.uri, _stored_identity(store_identity)) != expected:
        raise InvalidDataError("fetch.uri", "response identity differs from request")
    index = parse_index(result.index.raw, uri.store, uri.id, store_identity=store_identity)
    selected = uri.digest or index.default_revision_digest
    if selected not in index.revisions:
        raise InvalidDataError("fetch.index", "selected revision is absent from the publication history")
    revision = verify_content(result.files, selected)
    if revision.metadata.id != uri.id:
        raise InvalidDataError("fetch.metadata", "revision identity differs from request")
    return index, revision


def project_content(
    uri: CraftUri, result: FetchResult, *, store_identity: StoreIdentity = exact_store
) -> FetchContentResult:
    """Project verified source bytes for the same content path used by RPC consumers."""
    index, revision = validate_content_result(uri, result, store_identity=store_identity)
    manifest = inspect_manifest(revision.files.get(CRAFT_MANIFEST_FILENAME), revision.digest)
    text = split_craft_document(revision.files.get(CRAFT_DOCUMENT_FILENAME).content)[1]
    return FetchContentResult(
        uri, index, CraftContent(manifest, revision.metadata, text, revision.files), result.browser_url
    )


def validate_content_projection(
    uri: CraftUri, result: FetchContentResult, *, store_identity: StoreIdentity = exact_store
) -> tuple[CraftIndex, CraftContent]:
    """Validate identity, publication and declarations from a trusted backend."""
    validate_browser_url(result.browser_url, uri.store)
    if craft_identity(result.uri, _stored_identity(store_identity)) != craft_identity(uri, store_identity):
        raise InvalidDataError("fetch.uri", "response identity differs from request")
    index = parse_index(result.index.raw, uri.store, uri.id, store_identity=store_identity)
    selected = uri.digest or index.default_revision_digest
    if selected not in index.revisions or result.content.digest != selected:
        raise InvalidDataError("fetch.index", "response does not select the requested published revision")
    content = parse_content(
        parse_manifest(dump(result.content.manifest.document()), selected),
        result.content.metadata.raw,
        result.content.text,
        yaml_document=False,
    )
    if content.metadata.id != uri.id:
        raise InvalidDataError("fetch.metadata", "revision identity differs from request")
    return index, content


def validate_store_search(
    request: StoreSearchRequest,
    hits: tuple[StoreSearchHit, ...],
    *,
    addressing: BackendAddressing | None = None,
) -> tuple[StoreSearchHit, ...]:
    """Validate bounded candidate locations without accepting identity or trust."""
    store_identity = _stored_identity(addressing.store_identity if addressing is not None else exact_store)
    if not isinstance(hits, tuple) or any(
        not isinstance(hit, StoreSearchHit) or not isinstance(hit.store_uri, StoreUri) for hit in hits
    ):
        raise InvalidDataError("stores/search", "backend must return StoreSearchHits")
    for hit in hits:
        validate_browser_url(hit.browser_url, hit.store_uri)
        match = hit.match
        if match is not None and (
            request.query is None
            or not isinstance(match, MetadataMatch)
            or not isinstance(match.field, str)
            or not 1 <= len(match.field) <= MAX_STORE_MATCH_FIELD_CHARS
            or not match.field.strip()
            or not isinstance(match.text, str)
            or not 1 <= len(match.text) <= MAX_EXCERPT_CHARS
            or not match.text.strip()
        ):
            raise InvalidDataError("stores/search", "invalid match evidence")
        if match is not None:
            try:
                match.field.encode("utf-8")
                match.text.encode("utf-8")
            except UnicodeError as exc:
                raise InvalidDataError("stores/search", "invalid match evidence") from exc
    stores = tuple(hit.store_uri for hit in hits)
    if len(stores) > request.limit or len({store_identity(store) for store in stores}) != len(stores):
        raise InvalidDataError("stores/search", "duplicate stores or result exceeds limit")
    _validate_addresses(stores, addressing)
    if request.store_uri_prefix is not None and any(
        not str(exact_store(store)).startswith(request.store_uri_prefix) for store in stores
    ):
        raise InvalidDataError("stores/search", "store falls outside requested prefix")
    return hits


def _content_path(path: str) -> None:
    check_path(path)
    if path != CRAFT_DOCUMENT_FILENAME and "/" not in path:
        raise InvalidDataError("search", f"expected {CRAFT_DOCUMENT_FILENAME} or a asset path")


def _validate_match(match: MetadataMatch | ContentMatch) -> None:
    if not isinstance(match, (MetadataMatch, ContentMatch)):
        raise InvalidDataError("search", "expected metadata or content evidence")
    if not isinstance(match.text, str) or not 1 <= len(match.text) <= MAX_EXCERPT_CHARS:
        raise InvalidDataError("search", "evidence text exceeds its bounds")
    if isinstance(match, MetadataMatch):
        if match.field not in ("name", "description", "applicability_contexts", "tags"):
            raise InvalidDataError("search", "unknown searchable metadata field")
        return
    _content_path(match.path)
    if (
        type(match.start_line) is not int
        or type(match.end_line) is not int
        or not 1 <= match.start_line <= match.end_line
        or match.text.count("\n") != match.end_line - match.start_line
    ):
        raise InvalidDataError("search", "preview line count differs from its source interval")


def _validate_hit(hit: SearchHit) -> None:
    if not isinstance(hit, SearchHit) or not isinstance(hit.craft, SearchEntry) or not isinstance(hit.craft.raw, bytes):
        raise InvalidDataError("search", "expected a search summary")
    parsed = parse_search_summary(hit.craft.raw)
    validate_browser_url(hit.browser_url, parsed.uri.store)
    if (hit.craft.uri, hit.craft.default_revision_digest, hit.craft.name, hit.craft.description) != (
        parsed.uri,
        parsed.default_revision_digest,
        parsed.name,
        parsed.description,
    ):
        raise InvalidDataError("search", "summary fields differ from its document")
    if (
        not isinstance(hit.matches, tuple)
        or len(hit.matches) > MAX_MATCHES
        or type(hit.matches_truncated) is not bool
        or (hit.matches_truncated and len(hit.matches) != MAX_MATCHES)
    ):
        raise InvalidDataError("search", "invalid evidence bounds or truncation")
    for match in hit.matches:
        _validate_match(match)


def _validate_omission(item: ResultLimit | SkippedContent) -> None:
    if isinstance(item, ResultLimit) and item.reason == "result_limit":
        return
    if not isinstance(item, SkippedContent) or item.reason not in (
        "unsupported_media_type",
        "invalid_utf8",
        "file_too_large",
    ):
        raise InvalidDataError("search", "unknown search omission")
    if not isinstance(item.uri, CraftUri) or not isinstance(item.uri.store, StoreUri) or item.uri.digest is None:
        raise InvalidDataError("search", "skipped files require pinned revision identities")
    CraftUri.parse(str(item.uri))
    _content_path(item.path)


def validate_search_structure(result: SearchResult) -> SearchResult:
    """Validate typed search summaries, evidence, omissions and safe failures."""
    if not isinstance(result, SearchResult) or any(
        not isinstance(items, tuple) for items in (result.hits, result.skipped, result.errors)
    ):
        raise InvalidDataError("search", "expected a SearchResult with tuple collections")
    if len(result.hits) > MAX_SEARCH_LIMIT:
        raise InvalidDataError("search", "result exceeds the protocol limit")
    for hit in result.hits:
        _validate_hit(hit)
    for item in result.skipped:
        _validate_omission(item)
    if sum(isinstance(item, ResultLimit) for item in result.skipped) > 1:
        raise InvalidDataError("search", "duplicate result limit detail")
    for error in result.errors:
        if (
            not isinstance(error, SearchFailure)
            or error.code not in SEARCH_FAILURES
            or not isinstance(error.details, ErrorDetails)
            or (error.store is not None and not isinstance(error.store, StoreUri))
            or (error.store is None and error.code != CspErrorCode.UNAVAILABLE)
        ):
            raise InvalidDataError("search", "invalid search failure")
    return result


def validate_search_result(
    request: SearchRequest,
    result: SearchResult,
    *,
    addressing: BackendAddressing | None = None,
) -> SearchResult:
    """Validate search identity, bounds, scope, filters and matching evidence."""
    request_identity = addressing.store_identity if addressing is not None else exact_store
    store_identity = _stored_identity(request_identity)
    validate_search_structure(result)
    identities = [craft_identity(hit.craft.uri, store_identity) for hit in result.hits]
    if (
        len(identities) > request.limit
        or len(set(identities)) != len(identities)
        or (any(isinstance(item, ResultLimit) for item in result.skipped) and len(identities) != request.limit)
    ):
        raise InvalidDataError("search", "duplicate results or result exceeds limit")
    stores = [hit.craft.uri.store for hit in result.hits]
    skipped_files = [item for item in result.skipped if isinstance(item, SkippedContent)]
    if request.craft_id is not None and any(item.uri.id != request.craft_id for item in skipped_files):
        raise InvalidDataError("search", "skipped file does not match the Craft ID filter")
    stores.extend(item.uri.store for item in skipped_files)
    _validate_addresses(stores + [error.store for error in result.errors if error.store is not None], addressing)
    stores = [store_identity(store) for store in stores]
    failed_stores = {store_identity(error.store) for error in result.errors if error.store is not None}
    if any(store in failed_stores for store in stores):
        raise InvalidDataError("search", "failed store returned results or file omissions")
    stores.extend(failed_stores)
    scope = {request_identity(store) for store in request.stores} if request.stores is not None else None
    if scope is not None and any(store not in scope for store in stores):
        raise InvalidDataError("search", "result, omission or failure falls outside requested scope")
    if (request.query is None or request.target == "metadata") and skipped_files:
        raise InvalidDataError("search", "content cannot be skipped outside content search")
    for hit in result.hits:
        _validate_evidence(request, hit)
    orders = (search_order(hit, query=request.query, store_identity=store_identity) for hit in result.hits)
    if any(previous > current for previous, current in pairwise(orders)):
        raise InvalidDataError("search", "results violate search ordering")
    return result


def _validate_addresses(stores: list[StoreUri] | tuple[StoreUri, ...], addressing: BackendAddressing | None) -> None:
    if addressing is not None:
        for store in stores:
            try:
                addressing.validate_store(store)
            except (CspError, OperationError) as exc:
                raise InvalidDataError("result", "store falls outside registered address scope") from exc


def _evidence_text(data: dict, match: MetadataMatch | ContentMatch) -> str:
    if isinstance(match, MetadataMatch):
        field = "default_revision_name" if match.field == "name" else match.field
        value = data.get(field) or []
        values = [value] if isinstance(value, str) else value
        if not any(match.text in item for item in values):
            raise InvalidDataError("search", "evidence differs from catalog metadata")
    return match.text


def _validate_evidence(request: SearchRequest, hit: SearchHit) -> None:
    if request.craft_id is not None and hit.craft.uri.id != request.craft_id:
        raise InvalidDataError("search", "result does not match the Craft ID filter")
    data = load(hit.craft.raw, "catalog entry")
    if any(
        value is not None and value not in (data.get(attribute) or [])
        for attribute, value in (("authors", request.author), ("kinds", request.kind), ("tags", request.tag))
    ):
        raise InvalidDataError("search", "result does not match exact filters")
    if (request.query is None and hit.matches) or (request.query is not None and not hit.matches):
        raise InvalidDataError("search", "evidence does not agree with query presence")
    for match in hit.matches:
        target = "content" if isinstance(match, ContentMatch) else "metadata"
        if request.target not in ("all", target):
            raise InvalidDataError("search", "evidence falls outside the requested target")
        text = _evidence_text(data, match)
        if request.query is not None:
            if not request.query.case_sensitive:
                text = text.casefold()
            if not any(term in text for term in request.query.terms()):
                raise InvalidDataError("search", "evidence does not match query")
