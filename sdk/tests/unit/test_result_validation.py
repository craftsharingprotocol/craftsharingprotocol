"""Request-dependent validation at direct and RPC backend boundaries."""

from dataclasses import replace

import pytest
from helpers import OTHER_ID, STORE, URI, BackendStub, RpcResolution, response, search_result, store_metadata

from csp_sdk.backend import (
    BackendOperations,
    ResolveResult,
    SearchFailure,
    SearchQuery,
    SearchRequest,
    SearchResult,
    SkippedContent,
    UriPrefixAddressing,
)
from csp_sdk.backend.validation import validate_fetch_result, validate_search_result
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model.catalog import parse_search_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.wire import encode_search
from csp_sdk.testing import check_retrieval

INVALID_STORED_DATA = 1008


@pytest.mark.parametrize("fault", ["craft", "store", "revision"])
def test_fetch_rejects_another_requested_identity(fault: str) -> None:
    """Backend identity cannot select which request the server claims to satisfy."""
    fetched = response()
    changed = {
        "craft": replace(URI, id=OTHER_ID),
        "store": replace(URI, store=StoreUri("csp+https://github.com/other/store")),
        "revision": replace(URI, digest=fetched.index.default_revision_digest),
    }
    fetched = replace(fetched, uri=changed[fault])
    operations = BackendOperations(fetch=lambda _: fetched, resolve=lambda store: ResolveResult(store_metadata(store)))
    with pytest.raises(InvalidDataError, match="response identity differs"):
        validate_fetch_result(URI, fetched)
    with pytest.raises(InvalidDataError):
        Client(BackendStub(operations, addressing=UriPrefixAddressing("csp+https://")), MemoryIndexState()).fetch(URI)
    with pytest.raises(InvalidDataError):
        check_retrieval(BackendStub(operations, addressing=UriPrefixAddressing("csp+https://")), URI)
    with pytest.raises(RpcError) as failure:
        Dispatcher(BackendStub(operations=operations, addressing=UriPrefixAddressing("csp+https://"))).call(
            "crafts/fetch", {"craft_uri": str(URI)}
        )
    assert failure.value.code == INVALID_STORED_DATA


@pytest.mark.parametrize("fault", ["query", "scope", "limit", "scheme", "failed-hit", "failed-file"])
def test_search_rejects_results_inconsistent_with_request(fault: str) -> None:
    """RPC uses the same scope, evidence and coverage checks as direct callers."""
    result = search_result()
    request = SearchRequest(query=SearchQuery("retry-after"))
    scheme = "csp+https"
    if fault == "query":
        request = replace(request, query=SearchQuery("absent"))
    elif fault == "scope":
        request = replace(request, stores=(StoreUri("csp+https://github.com/other/store"),))
    elif fault == "limit":
        first = result.hits[0]
        data = load(first.craft.raw, "summary")
        data.update(id=OTHER_ID, uri=str(CraftUri(STORE, OTHER_ID)))
        second = replace(first, craft=parse_search_summary(dump(data)))
        result = replace(result, hits=(*result.hits, second))
        request = replace(request, limit=1)
    elif fault == "scheme":
        scheme = "csp+demo"
    else:
        if fault == "failed-file":
            pinned = replace(URI, digest=result.hits[0].craft.default_revision_digest)
            result = SearchResult(skipped=(SkippedContent(pinned, "references/image.png", "unsupported_media_type"),))
        result = replace(result, errors=(SearchFailure("PermissionDenied", STORE),))
    with pytest.raises(InvalidDataError):
        validate_search_result(request, result, addressing=UriPrefixAddressing(f"{scheme}://"))
    if fault != "scheme":
        client = Client(
            BackendStub(
                BackendOperations(fetch=lambda _: response(), search=lambda _: result),
                addressing=UriPrefixAddressing("csp+https://"),
            ),
            MemoryIndexState(),
        )
        with pytest.raises(InvalidDataError):
            client.search.search(request)
    operations = BackendOperations(fetch=lambda _: response(), resolve=RpcResolution().resolve, search=lambda _: result)
    with pytest.raises(RpcError) as failure:
        Dispatcher(BackendStub(operations=operations, addressing=UriPrefixAddressing(f"{scheme}://"))).call(
            "crafts/search", encode_search(request)
        )
    assert failure.value.code == INVALID_STORED_DATA


@pytest.mark.parametrize("code", ["PermissionDenied", "InvalidStoredData"])
def test_only_backend_unavailability_can_omit_failed_store(code: str) -> None:
    """A store-specific failure must identify its scope."""
    with pytest.raises(InvalidDataError, match="invalid search failure"):
        validate_search_result(SearchRequest(), SearchResult(errors=(SearchFailure(code),)))


def test_failed_store_preserves_another_stores_results() -> None:
    """Failure details do not discard successful, independently scoped results."""
    result = replace(
        search_result(), errors=(SearchFailure("Unavailable", StoreUri("csp+https://github.com/other/store")),)
    )
    request = SearchRequest(query=SearchQuery("retry-after"), target="all")
    assert validate_search_result(request, result, addressing=UriPrefixAddressing("csp+https://")) is result
