"""Store candidates stay bounded and untrusted across direct and RPC clients."""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from fixtures.read_only_backend import URI, make_backend
from helpers import BackendStub, registration
from test_rpc_client import fixture_peer

from csp_sdk.backend import MetadataMatch, StoreSearchHit, StoreSearchQuery, StoreSearchRequest, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState, connect_stdio
from csp_sdk.errors import OperationError
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc.dispatch import INTERNAL_ERROR, INVALID_PARAMS, METHOD_NOT_FOUND, Dispatcher, dispatch_line


def test_optional_store_search_and_direct_client() -> None:
    """Store search is absent unless supplied and does not read or resolve candidates."""
    backend = make_backend()
    assert Client(backend, MemoryIndexState()).store_search is None
    assert "stores/search" not in Dispatcher(backend).methods
    search = Mock(return_value=(StoreSearchHit(URI.store),))
    fetch, resolve = Mock(), Mock()
    backend = BackendStub(
        replace(backend.operations, fetch=fetch, resolve=resolve, search_stores=search),
        addressing=backend.addressing,
    )
    client = Client(backend, MemoryIndexState())
    assert client.store_search.search(limit=1) == (StoreSearchHit(URI.store),)
    search.assert_called_once_with(StoreSearchRequest(1))
    fetch.assert_not_called()
    resolve.assert_not_called()


def test_query_reaches_direct_and_rpc_backends() -> None:
    """Plain search text survives both client paths without resolving stores."""
    operation = Mock(return_value=(StoreSearchHit(URI.store),))
    backend = BackendStub(
        replace(make_backend().operations, search_stores=operation), addressing=UriPrefixAddressing("csp+demo://")
    )
    query = StoreSearchQuery("api resilience")
    client = Client(backend, MemoryIndexState())
    assert client.store_search.search(query=query) == (StoreSearchHit(URI.store),)
    operation.assert_called_once_with(StoreSearchRequest(query=query))
    operation.reset_mock()
    dispatcher = Dispatcher(backend)
    assert dispatcher.call("stores/search", {"query": {"text": query.text}}) == {
        "hits": [{"store": {"uri": str(URI.store)}}]
    }
    operation.assert_called_once_with(StoreSearchRequest(query=query))
    assert "stores/discover" not in dispatcher.methods
    reply = dispatch_line(dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/discover"}))
    assert reply["error"]["code"] == METHOD_NOT_FOUND


def test_browser_url_and_match_survive_direct_rpc_and_stdio_clients(tmp_path: Path) -> None:
    """Presentation data round-trips, with the match restricted to text search."""
    hit = StoreSearchHit(
        URI.store, MetadataMatch("description", "API resilience patterns."), "https://example.com/team/store"
    )
    operation = Mock(return_value=(hit,))
    backend = BackendStub(
        replace(make_backend().operations, search_stores=operation), addressing=UriPrefixAddressing("csp+demo://")
    )
    query = StoreSearchQuery("api resilience")
    assert Client(backend, MemoryIndexState()).store_search.search(query=query) == (hit,)
    result = Dispatcher(backend).call("stores/search", {"query": {"text": query.text}})
    assert result == {
        "hits": [
            {
                "store": {"uri": str(URI.store), "browser_url": hit.browser_url},
                "match": {"field": "description", "text": hit.match.text},
            }
        ]
    }
    mode = fixture_peer(tmp_path, {"stores/search": result})
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        assert client.store_search.search(query=query) == (hit,)
        with pytest.raises(InvalidDataError, match="invalid match"):
            client.store_search.search()


@pytest.mark.parametrize(
    "match",
    [
        None,
        {},
        {"field": "description"},
        {"field": "description", "text": ""},
        {"field": "description", "text": " "},
        {"field": "", "text": "API"},
        {"field": "x" * 257, "text": "API"},
        {"field": "description", "text": "x" * 2049},
        {"field": "description", "text": "API", "score": 1},
    ],
)
def test_invalid_wire_evidence_is_rejected(tmp_path: Path, match: object) -> None:
    """Null, open and unbounded excerpts are rejected at the wire boundary."""
    mode = fixture_peer(tmp_path, {"stores/search": {"hits": [{"store": {"uri": str(URI.store)}, "match": match}]}})
    with (
        connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client,
        pytest.raises(InvalidDataError),
    ):
        client.store_search.search(query=StoreSearchQuery("API"))


def test_duplicate_locations_with_different_evidence_are_rejected() -> None:
    """The uniqueness rule belongs to candidate locations rather than excerpts."""
    hits = tuple(StoreSearchHit(URI.store, MetadataMatch("description", word)) for word in ("API", "resilience"))
    backend = BackendStub(
        replace(make_backend().operations, search_stores=lambda _: hits), addressing=UriPrefixAddressing("csp+demo://")
    )
    with pytest.raises(InvalidDataError, match="duplicate stores"):
        Client(backend, MemoryIndexState()).store_search.search(query=StoreSearchQuery("API resilience"))


@pytest.mark.parametrize("text", ["", " ", "\t", "a\nb", "a\rb", "a\x00b", "a" * 257, None, 42, True])
def test_invalid_query_text_is_rejected(text: object) -> None:
    """Direct and wire validation reject invalid text before the backend runs."""
    with pytest.raises(OperationError):
        StoreSearchQuery(text)
    operation = Mock(return_value=())
    dispatcher = Dispatcher(
        BackendStub(
            replace(make_backend().operations, search_stores=operation), addressing=UriPrefixAddressing("csp+demo://")
        )
    )
    reply = dispatch_line(
        dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": {"query": {"text": text}}})
    )
    assert reply["error"]["code"] == INVALID_PARAMS
    operation.assert_not_called()


@pytest.mark.parametrize(
    "query", [None, "api", {}, {"text": "api", "case_sensitive": True}, {"text": "api", "mode": "literal"}]
)
def test_query_shape_is_strict(query: object) -> None:
    """Only the text member is supported and absent queries must be omitted."""
    operation = Mock(return_value=())
    dispatcher = Dispatcher(
        BackendStub(
            replace(make_backend().operations, search_stores=operation), addressing=UriPrefixAddressing("csp+demo://")
        )
    )
    reply = dispatch_line(
        dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": {"query": query}})
    )
    assert reply["error"]["code"] == INVALID_PARAMS
    operation.assert_not_called()


@pytest.mark.parametrize("limit", [0, -1, 1001, True, 1.5, "1", None])
def test_invalid_limits_do_not_reach_backend(limit: object) -> None:
    """Strict bounds apply before a direct backend operation can run."""
    search = Mock()
    client = Client(
        BackendStub(
            replace(make_backend().operations, search_stores=search), addressing=UriPrefixAddressing("csp+demo://")
        ),
        MemoryIndexState(),
    )
    with pytest.raises(OperationError) as error:
        client.store_search.search(limit=limit)
    assert error.value.code == "InvalidParameter"
    search.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [{}, {"limit": 1}, {"limit": 1000}, {"store_uri_prefix": "csp+demo://"}, {"store_uri_prefix": "csp+DEMO://"}],
)
def test_dispatch_defaults_and_bounds(params: dict) -> None:
    """The RPC boundary translates documented defaults and the optional URI prefix."""
    search = Mock(return_value=(StoreSearchHit(URI.store),))
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(make_backend().operations, search_stores=search),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    assert dispatcher.call("stores/search", params) == {"hits": [{"store": {"uri": str(URI.store)}}]}
    search.assert_called_once_with(StoreSearchRequest(params.get("limit", 100), params.get("store_uri_prefix")))


@pytest.mark.parametrize("prefix", ["csp+DEMO://Team/", "csp+demo://Team/", "csp+Demo://team/"])
def test_store_search_prefix_normalizes_scheme_but_preserves_location_case(prefix: str) -> None:
    """Candidate validation compares schemes without case and locations literally."""
    candidate = StoreUri("csp+Demo://Team/store")
    search = Mock(return_value=(StoreSearchHit(candidate),))
    backend = BackendStub(
        replace(make_backend().operations, search_stores=search), addressing=UriPrefixAddressing("csp+demo://")
    )
    client = Client(backend, MemoryIndexState())
    if "team/" in prefix:
        with pytest.raises(InvalidDataError, match="outside requested prefix"):
            client.store_search.search(store_uri_prefix=prefix)
    else:
        assert client.store_search.search(store_uri_prefix=prefix) == (StoreSearchHit(candidate),)
        search.assert_called_once_with(StoreSearchRequest(store_uri_prefix="csp+demo://Team/"))


@pytest.mark.parametrize("params", [{"offset": 0}, {"limit": 0}, {"limit": 1001}, {"limit": True}, {"limit": None}])
def test_rpc_rejects_invalid_requests(params: dict) -> None:
    """Offset and malformed bounds fail before invoking the supplied operation."""
    search = Mock()
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(make_backend().operations, search_stores=search),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    result = dispatch_line(dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": params}))
    assert result["error"]["code"] == INVALID_PARAMS
    search.assert_not_called()


@pytest.mark.parametrize(
    "stores",
    [(URI.store, URI.store), (URI.store, StoreUri("csp+demo://other/store")), (StoreUri("csp+other://team/store"),)],
)
def test_server_rejects_invalid_candidates(stores: tuple) -> None:
    """A backend cannot advertise a successful duplicate, oversized or cross-scheme result."""
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(
                make_backend().operations,
                search_stores=Mock(return_value=tuple(StoreSearchHit(store) for store in stores)),
            ),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    result = dispatch_line(
        dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": {"limit": 1}})
    )
    assert result["error"]["code"] == INTERNAL_ERROR


@pytest.mark.parametrize(("code", "rpc_code"), [("PermissionDenied", 1003), ("Unavailable", 1009)])
def test_store_search_failures_are_preserved(code: str, rpc_code: int) -> None:
    """Permission and availability failures never become successful empty listings."""
    search = Mock(side_effect=OperationError.from_code(code, "private host diagnostic"))
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(make_backend().operations, search_stores=search),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    result = dispatch_line(dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/search"}))
    assert result["error"]["code"] == rpc_code
    assert "private host diagnostic" not in str(result)


@pytest.mark.parametrize("stores", [(URI.store, URI.store), (URI.store, StoreUri("csp+demo://other/store")), ("bad",)])
def test_direct_client_rejects_invalid_candidates(stores: tuple) -> None:
    """Duplicate, excessive and non-URI results cannot pass through the facade."""
    backend = replace(
        make_backend().operations, search_stores=Mock(return_value=tuple(StoreSearchHit(store) for store in stores))
    )
    with pytest.raises(InvalidDataError):
        Client(
            BackendStub(backend, addressing=UriPrefixAddressing("csp+demo://")), MemoryIndexState()
        ).store_search.search(limit=1)


@pytest.mark.parametrize(
    "page",
    [
        {"hits": [{"store": {"uri": "csp+other://team/store"}}]},
        {"hits": [{"store": {"uri": "bad"}}]},
        {"hits": [{"store": {"uri": str(URI.store)}}, {"store": {"uri": str(URI.store)}}]},
        {"hits": [{"store": {"uri": str(URI.store)}}, {"store": {"uri": "csp+demo://other/store"}}]},
        {"hits": [{"store_uri": str(URI.store)}]},
        {"hits": [{"store": {}}]},
        {"hits": [{"store": {"uri": str(URI.store), "description": "Extra field"}}]},
        {"hits": [{"store": {"uri": str(URI.store), "view_url": "https://example.com/store"}}]},
        {"hits": [{"store": {"uri": str(URI.store), "browser_url": None}}]},
        {"hits": [{"store": {"uri": str(URI.store), "browser_url": "https://alice@example.com/store"}}]},
        {"hits": [{"store": {"uri": str(URI.store), "browser_url": "file:///tmp/store"}}]},
        {"hits": [], "next_cursor": "untrusted"},
        {"hits": None},
        {"stores": []},
    ],
)
def test_stdio_rejects_untrusted_candidates(tmp_path: Path, page: dict) -> None:
    """An independent peer cannot escape the scheme, shape or requested bound."""
    mode = fixture_peer(tmp_path, {"stores/search": page})
    with (
        connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client,
        pytest.raises((InvalidDataError, ValueError)),
    ):
        client.store_search.search(limit=1)


def test_stdio_searches_without_resolving(tmp_path: Path) -> None:
    """A real subprocess exposes store search as an independent optional concern."""
    mode = fixture_peer(tmp_path, {"stores/search": {"hits": [{"store": {"uri": str(URI.store)}}]}})
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        assert client.store_search.search() == (StoreSearchHit(URI.store),)
    assert (tmp_path / "requests").read_text().splitlines() == ["rpc.discover", "stores/search"]


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "alice/",
        "gh:/alice/",
        "csp+https://github.com/alice/?q=foo",
        "csp+https://github.com/alice/#craft",
        "csp+https://github.com/a%/",
        True,
    ],
)
def test_invalid_prefix_does_not_reach_backend(prefix: object) -> None:
    """URI prefixes require a complete scheme and valid path-segment characters."""
    search = Mock()
    client = Client(
        BackendStub(
            replace(make_backend().operations, search_stores=search), addressing=UriPrefixAddressing("csp+demo://")
        ),
        MemoryIndexState(),
    )
    with pytest.raises(OperationError) as error:
        client.store_search.search(store_uri_prefix=prefix)
    assert error.value.code == "InvalidParameter"
    search.assert_not_called()


@pytest.mark.parametrize("prefix", [None, "", "alice/", "csp+demo://team/?q=x", "csp+other://team/"])
def test_rpc_rejects_invalid_prefix_before_backend(prefix: object) -> None:
    """Malformed, null and cross-scheme prefixes cannot invoke the backend."""
    search = Mock()
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(make_backend().operations, search_stores=search),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    result = dispatch_line(
        dispatcher,
        dump({"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": {"store_uri_prefix": prefix}}),
    )
    assert result["error"]["code"] == INVALID_PARAMS
    search.assert_not_called()


def test_prefix_is_checked_on_direct_and_server_results() -> None:
    """A backend's out-of-prefix candidates are rejected independently of its filter."""
    backend = replace(make_backend().operations, search_stores=Mock(return_value=(StoreSearchHit(URI.store),)))
    with pytest.raises(InvalidDataError):
        Client(
            BackendStub(backend, addressing=UriPrefixAddressing("csp+demo://")), MemoryIndexState()
        ).store_search.search(store_uri_prefix="csp+demo://other/")
    result = dispatch_line(
        Dispatcher(BackendStub(operations=backend, addressing=UriPrefixAddressing("csp+demo://"))),
        dump(
            {"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": {"store_uri_prefix": "csp+demo://other/"}}
        ),
    )
    assert result["error"]["code"] == INTERNAL_ERROR


def test_stdio_sends_prefix_and_checks_results(tmp_path: Path) -> None:
    """The wire preserves the prefix and refuses candidates outside it."""
    mode = fixture_peer(tmp_path, {"stores/search": {"hits": [{"store": {"uri": str(URI.store)}}]}})
    prefix = str(URI.store).rsplit("/", 1)[0] + "/"
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        assert client.store_search.search(
            query=StoreSearchQuery("api resilience"), store_uri_prefix=prefix, limit=1
        ) == (StoreSearchHit(URI.store),)
        with pytest.raises(InvalidDataError):
            client.store_search.search(store_uri_prefix="csp+demo://other/")
        with pytest.raises(OperationError) as error:
            client.store_search.search(store_uri_prefix="csp+other://team/")
        assert error.value.code == "UnsupportedScheme"
    sent = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    assert sent[1]["params"] == {"query": {"text": "api resilience"}, "store_uri_prefix": prefix, "limit": 1}
    assert [request["method"] for request in sent] == ["rpc.discover", "stores/search", "stores/search"]
