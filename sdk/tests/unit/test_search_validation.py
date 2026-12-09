"""Reusable search validation independent of the RPC representation."""

from dataclasses import replace

import pytest
from helpers import ID, OTHER_ID, STORE
from helpers import search_result as sample

from csp_sdk.backend import StoreSearchHit, UriPrefixAddressing
from csp_sdk.backend.contracts import StoreSearchRequest
from csp_sdk.backend.search import (
    ContentMatch,
    MetadataMatch,
    SearchHit,
    SearchQuery,
    SearchRequest,
    SearchResult,
    SkippedContent,
)
from csp_sdk.backend.validation import (
    validate_search_result,
    validate_search_structure,
    validate_store_search,
)
from csp_sdk.client.client import SearchClient
from csp_sdk.model.catalog import parse_search_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.search_codec import decode_result, encode_result
from csp_sdk.rpc.wire import decode_store_search


def test_direct_validation_preserves_business_result() -> None:
    """Backend authors and consumers validate the original result without serializing it."""
    result = sample()
    request = SearchRequest(query=SearchQuery("retry-after"), stores=(STORE,), target="all")
    assert validate_search_structure(result) is result
    assert validate_search_result(request, result) is result
    assert SearchClient(lambda _: result).search(request) is result
    assert validate_search_result(request, decode_result(encode_result(result))) == result


def test_summary_attributes_must_agree_with_the_document() -> None:
    """A forged parsed identity cannot bypass scope checks through valid raw metadata."""
    result = sample()
    hit = result.hits[0]
    wrong_uri = replace(hit.craft.uri, store=StoreUri("csp+https://github.com/other/store"))
    result = replace(result, hits=(replace(hit, craft=replace(hit.craft, uri=wrong_uri)),))
    with pytest.raises(InvalidDataError, match="summary fields differ"):
        validate_search_structure(result)
    with pytest.raises(InvalidDataError):
        encode_result(result)


@pytest.mark.parametrize(
    "match",
    [
        ContentMatch("references/ref.txt", 1, 2, "retry-after"),
        ContentMatch("references/ref.txt", start_line=True, end_line=1, text="retry-after"),
        ContentMatch("references/ref.txt", 1, 1, "x" * 2049),
        ContentMatch("references/../ref.txt", 1, 1, "retry-after"),
    ],
)
def test_typed_evidence_cannot_bypass_bounds(match: ContentMatch) -> None:
    """Business dataclasses require the same evidence checks as a decoded response."""
    result = sample()
    result = replace(result, hits=(replace(result.hits[0], matches=(match,)),))
    with pytest.raises(InvalidDataError):
        validate_search_structure(result)


def test_request_validation_is_separate_from_result_structure() -> None:
    """Well-formed evidence can still disagree with the requested literal."""
    result = sample()
    assert validate_search_structure(result) is result
    with pytest.raises(InvalidDataError, match="match query"):
        validate_search_result(SearchRequest(query=SearchQuery("unrelated"), target="all"), result)
    with pytest.raises(InvalidDataError, match="exact filters"):
        validate_search_result(SearchRequest(query=SearchQuery("retry-after"), tag="missing", target="all"), result)


@pytest.mark.parametrize("boundary", ["relevance", "browse-uri", "lifecycle"])
def test_request_validation_requires_observable_search_order(boundary: str) -> None:
    """Well-formed backend hits still have to follow query, browse and lifecycle ordering."""
    hits = []
    query = None if boundary == "browse-uri" else SearchQuery("retry timeout")
    for index, identity in enumerate(sorted((ID, OTHER_ID))):
        data = load(sample().hits[0].craft.raw, "search fixture")
        description = "Retry" if index == 0 else "Retry timeout"
        if boundary == "lifecycle":
            description = "Retry timeout" if index == 0 else "Retry"
        data.update(
            id=identity, uri=str(CraftUri(STORE, identity)), default_revision_name="procedure", description=description
        )
        if boundary == "lifecycle" and index == 0:
            data["deprecated"] = True
        hits.append(
            SearchHit(
                parse_search_summary(dump(data)),
                () if query is None else (MetadataMatch("description", description),),
            )
        )
    expected = tuple(hits) if boundary == "browse-uri" else tuple(reversed(hits))
    request = SearchRequest(query=query, stores=(STORE,))
    ordered = SearchResult(expected)
    assert validate_search_result(request, ordered) is ordered
    wrong = SearchResult(tuple(reversed(expected)))
    assert validate_search_structure(wrong) is wrong
    with pytest.raises(InvalidDataError, match="search ordering"):
        validate_search_result(request, wrong)
    with pytest.raises(InvalidDataError, match="search ordering"):
        validate_search_result(request, decode_result(encode_result(wrong)))


def test_search_order_validation_uses_registered_canonical_identity() -> None:
    """A backend's valid preserved alias is compared under its registered location rules."""
    addressing = UriPrefixAddressing("csp+https://", store_identity=lambda store: StoreUri(str(store).lower()))
    hits = []
    for owner in ("alice", "Zebra"):
        data = load(sample().hits[0].craft.raw, "search fixture")
        data["uri"] = str(CraftUri(StoreUri(f"csp+https://github.com/{owner}/store"), data["id"]))
        hits.append(SearchHit(parse_search_summary(dump(data))))
    result = SearchResult(tuple(hits))
    assert validate_search_result(SearchRequest(), result, addressing=addressing) is result
    assert result.hits[1].craft.uri.store == StoreUri("csp+https://github.com/Zebra/store")
    with pytest.raises(InvalidDataError, match="search ordering"):
        validate_search_result(SearchRequest(), SearchResult(tuple(reversed(hits))), addressing=addressing)


def test_store_search_validates_business_objects_and_wire_scope() -> None:
    """Both call paths apply the same candidate bounds, scheme and prefix checks."""
    request = StoreSearchRequest(limit=1, store_uri_prefix="csp+https://github.com/owner/")
    stores = (StoreSearchHit(StoreUri("csp+https://github.com/owner/store")),)
    assert validate_store_search(request, stores, addressing=UriPrefixAddressing("csp+https://")) is stores
    assert (
        decode_store_search(
            {"hits": [{"store": {"uri": str(stores[0].store_uri)}}]},
            request,
            addressing=UriPrefixAddressing("csp+https://"),
        )
        == stores
    )
    with pytest.raises(InvalidDataError, match="registered address scope"):
        validate_store_search(request, stores, addressing=UriPrefixAddressing("csp+other://"))
    with pytest.raises(InvalidDataError, match="requested prefix"):
        validate_store_search(request, (StoreSearchHit(STORE),))
    with pytest.raises(InvalidDataError, match="duplicate stores"):
        validate_store_search(StoreSearchRequest(), stores + stores)


def test_malformed_result_collections_raise_validation_errors() -> None:
    """Invalid runtime values do not escape through annotated dataclass fields."""
    with pytest.raises(InvalidDataError, match="tuple collections"):
        validate_search_structure(SearchResult(hits=[]))


def test_skipped_identity_requires_a_typed_store() -> None:
    """Direct clients cannot receive a string where the URI contract requires a StoreUri."""
    hit = sample().hits[0]
    uri = CraftUri(str(STORE), hit.craft.uri.id, hit.craft.default_revision_digest)
    omission = SkippedContent(uri, "references/image.png", "unsupported_media_type")

    with pytest.raises(InvalidDataError, match="pinned revision identities"):
        validate_search_structure(SearchResult(skipped=(omission,)))


def test_store_search_prefix_preserves_location_case() -> None:
    """Scheme normalization does not make location prefixes case-insensitive."""
    stores = (StoreSearchHit(StoreUri("csp+https://github.com/alice/store")),)
    assert validate_store_search(StoreSearchRequest(store_uri_prefix="csp+https://github.com/alice/"), stores) == stores
    with pytest.raises(InvalidDataError):
        validate_store_search(StoreSearchRequest(store_uri_prefix="csp+https://github.com/ALICE/"), stores)
