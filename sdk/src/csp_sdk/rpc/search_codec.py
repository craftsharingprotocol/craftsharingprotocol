"""Encode and validate bounded search results at the transport boundary."""

from pydantic import ValidationError

from csp_sdk.backend.search import (
    SEARCH_FAILURES,
    ContentMatch,
    MetadataMatch,
    ResultLimit,
    SearchFailure,
    SearchHit,
    SearchResult,
    SkippedContent,
)
from csp_sdk.backend.validation import validate_search_structure
from csp_sdk.errors import CspErrorCode, ErrorDetails
from csp_sdk.errors._codes import ERROR_NAMES
from csp_sdk.model.catalog import SearchEntry, search_summary_entry
from csp_sdk.model.documents import load
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.errors import encode_object
from csp_sdk.rpc.search_schemas import RESULT, ContentEvidence, MetadataEvidence, SearchMetadata, SkippedFileSchema


def _encode_match(match: MetadataMatch | ContentMatch) -> dict:
    if isinstance(match, ContentMatch):
        return {"path": match.path, "lines": f"{match.start_line}:{match.end_line}", "text": match.text}
    return {"field": match.field, "text": match.text}


def search_entry_document(entry: SearchEntry) -> dict:
    """Project verified search summaries for application output."""
    data = load(entry.raw, "catalog entry")
    name, digest = data.pop("default_revision_name"), data.pop("default_revision_digest")
    return {**data, "revision": {"digest": digest, "metadata": {"name": name}}}


def _encode_craft(hit: SearchHit) -> dict:
    # The catalog ID is carried by the URI. The remaining fields describe the selected revision.
    metadata = load(hit.craft.raw, "catalog entry")
    del metadata["id"]
    uri = metadata.pop("uri")
    updated_at = metadata.pop("updated_at")
    deprecated = metadata.pop("deprecated")
    digest = metadata.pop("default_revision_digest")
    authors = metadata.pop("authors")
    metadata["name"] = metadata.pop("default_revision_name")
    return {
        "uri": uri,
        **({"browser_url": hit.browser_url} if hit.browser_url is not None else {}),
        "revision": {
            "digest": digest,
            "metadata": SearchMetadata.model_validate(metadata).model_dump(exclude_unset=True),
            "authors": authors,
        },
        "updated_at": updated_at,
        "deprecated": deprecated,
    }


def encode_result(result: SearchResult, *, strict: bool = False) -> dict:
    """Serialize search summaries, bounded evidence, omissions and failures."""
    validate_search_structure(result)
    return {
        "hits": [
            {
                "craft": _encode_craft(hit),
                "matches": [_encode_match(match) for match in hit.matches],
                "matches_truncated": hit.matches_truncated,
            }
            for hit in result.hits
        ],
        "skipped": [
            {
                "reason": item.reason,
                **({"craft_uri": str(item.uri), "path": item.path} if isinstance(item, SkippedContent) else {}),
            }
            for item in result.skipped
        ],
        "errors": [
            {
                "error": encode_object(error.error, strict=strict),
                **({"store": str(error.store)} if error.store is not None else {}),
            }
            for error in result.errors
        ],
    }


def _failure(number: int, data: ErrorDetails | None, store: StoreUri | None) -> SearchFailure:
    """Keep a store failure; one whose code a search cannot carry still counts as unavailable."""
    details = data or ErrorDetails()
    code = ERROR_NAMES.get(number)
    if code not in SEARCH_FAILURES or (store is None and code != CspErrorCode.UNAVAILABLE):
        return SearchFailure.unavailable(store, details)
    return SearchFailure(CspErrorCode(code), store, details)


def _tolerant(value: object) -> object:
    """Decode each failure's details field by field so one bad field never rejects the result."""
    if not isinstance(value, dict) or not isinstance(value.get("errors"), list):
        return value
    errors = [
        {**item, "error": {**item["error"], "data": ErrorDetails.decode(item["error"]["data"]).public()}}
        if isinstance(item, dict) and isinstance(item.get("error"), dict) and "data" in item["error"]
        else item
        for item in value["errors"]
    ]
    return {**value, "errors": errors}


def _match(value: MetadataEvidence | ContentEvidence) -> MetadataMatch | ContentMatch:
    if isinstance(value, MetadataEvidence):
        return MetadataMatch(value.field, value.text)
    start, end = map(int, value.lines.split(":"))
    return ContentMatch(value.path, start, end, value.text)


def decode_result(value: object) -> SearchResult:
    """Reject malformed, out-of-bounds, or internally inconsistent search data."""
    try:
        parsed = RESULT.validate_python(_tolerant(value))
        result = SearchResult(
            hits=tuple(
                SearchHit(
                    search_summary_entry(
                        {
                            "uri": hit.craft.uri,
                            "id": CraftUri.parse(hit.craft.uri).id,
                            "updated_at": hit.craft.updated_at,
                            "deprecated": hit.craft.deprecated,
                            "default_revision_digest": hit.craft.revision.digest,
                            "authors": hit.craft.revision.authors,
                            **hit.craft.revision.metadata.model_dump(
                                by_alias=True, exclude={"name"}, exclude_none=True
                            ),
                            "default_revision_name": hit.craft.revision.metadata.name,
                        }
                    ),
                    tuple(_match(match) for match in hit.matches),
                    hit.matches_truncated,
                    hit.craft.browser_url,
                )
                for hit in parsed.hits
            ),
            skipped=tuple(
                SkippedContent(CraftUri.parse(item.craft_uri), item.path, item.reason)
                if isinstance(item, SkippedFileSchema)
                else ResultLimit()
                for item in parsed.skipped
            ),
            errors=tuple(
                _failure(error.error.code, error.error.data, StoreUri(error.store) if error.store else None)
                for error in parsed.errors
            ),
        )
        validate_search_structure(result)
    except (ValidationError, CspError, ValueError, TypeError) as exc:
        raise InvalidDataError("search", "invalid bounded search result") from exc
    return result
