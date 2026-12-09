"""Clients cannot choose backend search freshness policy."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import STORE, RpcResolution, response
from helpers import search_result as sample

from csp_sdk.backend import (
    BackendOperations,
    SearchQuery,
    SearchRequest,
    SearchResult,
    StaticBackend,
    UriPrefixAddressing,
    validate_search_result,
)
from csp_sdk.client.stdio import RpcSearch
from csp_sdk.client.transport import RpcSession
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc._requests import Search
from csp_sdk.rpc.discovery import LOCAL_LIMITS, decode_discovery
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.search_codec import decode_result, encode_result
from csp_sdk.rpc.wire import encode_search

INVALID_PARAMS = -32602


@pytest.mark.parametrize("target", ["metadata", "content", "all"])
def test_search_request_and_result_round_trip(target: str) -> None:
    """Direct and RPC clients share the same minimal search contract."""
    assert encode_search(SearchRequest()) == {}
    assert SearchRequest().target == Search.model_validate({}).request().target == "metadata"
    request = SearchRequest(stores=(STORE,), target=target)
    assert Search.model_validate(encode_search(request)).request() == request
    assert encode_search(request).get("target", "metadata") == target
    assert decode_result(encode_result(sample())) == sample()


def test_search_id_filter_serialization_and_response_validation() -> None:
    """Preserve the filter at the wire boundary and reject hits for a different Craft."""
    result = sample()
    identity = result.hits[0].craft.uri.id
    request = SearchRequest(
        stores=(STORE,), craft_id=identity, kind="procedure", query=SearchQuery("retry-after"), target="all"
    )
    params = encode_search(request)
    assert params["filters"] == {"id": identity, "kind": "procedure"}
    assert Search.model_validate(params).request() == request
    assert validate_search_result(request, result) == result
    other_id = identity[:-1] + ("0" if identity[-1] != "0" else "1")
    with pytest.raises(InvalidDataError, match="does not match the Craft ID"):
        validate_search_result(replace(request, craft_id=other_id), result)


@pytest.mark.parametrize("field", ["max-age-seconds", "max_age_seconds"])
@pytest.mark.parametrize("age", [0, 60, -1, 61, True, 1.5, "30", None])
def test_rpc_rejects_client_freshness_policy(field: str, age: object) -> None:
    """Unknown freshness parameters fail before any backend operation runs."""
    received = []

    def search(request: SearchRequest) -> SearchResult:
        received.append(request)
        return sample()

    operations = BackendOperations(fetch=lambda _: response(), resolve=RpcResolution().resolve, search=search)
    dispatcher = Dispatcher(StaticBackend(operations, UriPrefixAddressing(f"{STORE.scheme}://")))
    params = {**encode_search(SearchRequest(stores=(STORE,))), field: age}
    with pytest.raises(RpcError) as error:
        dispatcher.call("crafts/search", params)
    assert error.value.code == INVALID_PARAMS
    assert received == []


def test_discovery_does_not_advertise_client_freshness() -> None:
    """The advertised search parameters agree with runtime validation."""
    operations = BackendOperations(
        fetch=lambda _: response(), resolve=RpcResolution().resolve, search=lambda _: sample()
    )
    discovery = decode_discovery(
        Dispatcher(StaticBackend(operations, UriPrefixAddressing(f"{STORE.scheme}://"))).call("rpc.discover", {})
    )
    names = {item["name"] for item in discovery.parameters["crafts/search"]}
    assert "max-age-seconds" not in names


def test_search_stores_above_the_advertised_uri_list_limit_are_rejected_locally() -> None:
    """An RPC search never sends more store URIs than the backend accepts in one list."""
    session = Mock(spec=RpcSession, limits=replace(LOCAL_LIMITS, max_uri_list_items=1))
    session.registration.addressing = UriPrefixAddressing("csp+https://github.com/")
    request = SearchRequest(stores=(STORE, StoreUri("csp+https://github.com/alice/other")))
    with pytest.raises(OperationError) as error:
        RpcSearch(session).search(request)
    assert error.value.code == "InvalidParameter"
    assert error.value.message == "Search names 2 stores. The maximum is 1."
    session.request.assert_not_called()
