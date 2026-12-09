"""Named connections route each store to one configured backend without guessing."""

import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from helpers import ID, OTHER_ID, BackendStub, response, store_metadata

from csp_sdk.backend import (
    Backend,
    BackendOperations,
    CraftListRequest,
    FetchResult,
    LifecycleClear,
    MetadataMatch,
    MutationResult,
    ResolveResult,
    ResultLimit,
    SearchFailure,
    SearchHit,
    SearchQuery,
    SearchRequest,
    SearchResult,
    StoreAddressing,
    StoreAudience,
    StoreSearchHit,
    StoreSearchRequest,
    UriPrefixAddressing,
)
from csp_sdk.backend.addressing import scope_mismatch
from csp_sdk.backend.validation import project_content
from csp_sdk.client import Client, MemoryIndexState, StdioRegistration, open_stdio
from csp_sdk.client.connections import Connection, Connections
from csp_sdk.errors import (
    ErrorReason,
    InvalidParameterError,
    NotFoundError,
    OperationError,
    Resource,
    ResourceKind,
    TransportError,
    UnauthenticatedError,
    UnavailableError,
)
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.catalog import parse_search_summary, parse_summary, search_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreIdentity, exact_store
from csp_sdk.model.revision import catalog_entry, inspect_manifest, verify_revision
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.errors import INVALID_PARAMS
from csp_sdk.testing import check_retrieval, check_rpc_reads
from csp_sdk.toolbox.listing import list_page
from csp_sdk.toolbox.literal_search import metadata_search

RED = StoreUri("csp+team://space/red/catalog")
BLUE = StoreUri("csp+team://space/blue/catalog")
URI = CraftUri(RED, ID)


def test_whoami_routes_a_store_override_and_a_namespace_prefix() -> None:
    """An exact store uses its credential override, and a namespace uses its registration."""
    red = Mock(return_value="example.org/red")
    blue = Mock(return_value=None)
    override = Mock(return_value="example.org/override")
    red_scope = UriPrefixAddressing("csp+team://space/red/")
    connections = Connections(
        {
            "red": Connection(backend=BackendStub(replace(provider(RED), whoami=red), red_scope)),
            "blue": Connection(
                backend=BackendStub(replace(provider(BLUE), whoami=blue), UriPrefixAddressing("csp+team://space/blue/"))
            ),
        },
        store_connections={RED: Connection(backend=BackendStub(replace(provider(RED), whoami=override), red_scope))},
    )
    dispatcher = Dispatcher(connections)
    assert dispatcher.call("auth/whoami", {"store_uri_prefix": "CSP+TEAM://space/red/cat"}) == {
        "user_uri": "example.org/red"
    }
    assert dispatcher.call("auth/whoami", {"store_uri_prefix": "csp+team://space/blue/"}) == {"user_uri": None}
    client = Client(connections, MemoryIndexState())
    assert client.whoami(RED) == "example.org/override"
    assert client.whoami(BLUE) is None
    for prefix in ("csp+team://space/", "csp+team://space/red-other/"):
        with pytest.raises(RpcError) as failure:
            dispatcher.call("auth/whoami", {"store_uri_prefix": prefix})
        assert failure.value.code == INVALID_PARAMS
        assert failure.value.data
        assert failure.value.data["reason"] == "backend_scope_mismatch"
    red.assert_called_once_with("csp+team://space/red/cat")
    assert blue.call_args_list == [call("csp+team://space/blue/"), call(str(BLUE))]
    override.assert_called_once_with(str(RED))
    override.side_effect = InvalidDataError("auth/whoami", "invalid identity response")
    with pytest.raises(InvalidDataError, match="invalid identity response"):
        client.whoami(RED)
    red.assert_called_once_with("csp+team://space/red/cat")


def test_content_routes_and_proxies_without_original_file_reads() -> None:
    """Composing a registered adapter preserves its single-Fetch content path."""
    original = response(RED)
    content = project_content(URI, original)
    operations = replace(
        provider(RED),
        fetch=Mock(side_effect=AssertionError("unexpected source-file retrieval")),
        fetch_content=Mock(return_value=content),
    )
    backend = BackendStub(operations, UriPrefixAddressing("csp+team://"))
    connections = Connections({"team": Connection(backend=backend)})
    fetched = Client(connections, MemoryIndexState()).fetch_content(URI).for_use()
    assert fetched.metadata == content.content.metadata
    result = Dispatcher(connections).call("crafts/fetch", {"craft_uri": str(URI)})
    assert result["craft"]["revision"]["content"]["text"] == fetched.text
    operations.fetch.assert_not_called()
    assert operations.fetch_content.call_args_list == [call(URI), call(URI)]


def team_identity(store: StoreUri) -> StoreUri:
    """Compare team locations without case."""
    return StoreUri(str(store).lower()) if store.scheme == "csp+team" else store


@dataclass(frozen=True)
class RootAddressing:
    """Accept one canonical root under a shared team identity rule."""

    root: str
    schemes: frozenset[str] = frozenset({"csp+team"})
    store_identity: StoreIdentity = team_identity

    @property
    def scope(self) -> frozenset[str]:
        """Declare the configured root as the only scope prefix."""
        return frozenset({self.root})

    def validate_store(self, store: StoreUri) -> None:
        """Reject locations outside the configured root."""
        if not str(self.store_identity(store)).startswith(self.root):
            raise scope_mismatch()


def provider(store: StoreUri) -> BackendOperations:
    """Provide observable operations over one store fixture."""
    fetched = response(store)
    revision = verify_revision(fetched.files, fetched.index.default_revision_digest)
    hit = SearchHit(search_summary(parse_summary(dump(catalog_entry(str(store), fetched.index, revision)))))
    acknowledgement = MutationResult(fetched.uri, fetched.index.default_revision_digest, fetched.index)

    def fetch(uri: CraftUri) -> FetchResult:
        if uri.id != ID:
            raise NotFoundError("no such craft", resource=Resource(kind=ResourceKind.CRAFT))
        if uri.digest is not None and uri.digest != fetched.index.default_revision_digest:
            raise NotFoundError("no such revision", resource=Resource(kind=ResourceKind.REVISION))
        return replace(fetched, uri=uri)

    def list_crafts(request: CraftListRequest):  # noqa: ANN202 - Mock side effect.
        return list_page((parse_summary(dump(catalog_entry(str(request.store), fetched.index, revision))),), request)

    return BackendOperations(
        fetch=Mock(side_effect=fetch),
        list_crafts=Mock(side_effect=list_crafts),
        fetch_file=Mock(side_effect=lambda _, path: fetched.files.get(path)),
        resolve=Mock(return_value=ResolveResult(store_metadata(fetched.uri.store), StoreAudience(scope="personal"))),
        publish=Mock(return_value=acknowledgement),
        update=Mock(return_value=acknowledgement),
        deprecate=Mock(return_value=acknowledgement),
        revoke=Mock(return_value=acknowledgement),
        search=Mock(return_value=SearchResult((hit,))),
        search_stores=Mock(return_value=(StoreSearchHit(store),)),
        create_store=Mock(return_value=store),
        update_store=Mock(return_value=None),
    )


def _catalog_search(store: StoreUri) -> Callable[[SearchRequest], SearchResult]:
    """Search the fixture catalog by metadata, naming each Craft in the requested store spelling."""
    fetched = response(store)
    revision = verify_revision(fetched.files, fetched.index.default_revision_digest)

    def search(request: SearchRequest) -> SearchResult:
        scopes = request.stores or (store,)
        entries = [parse_summary(dump(catalog_entry(str(scope), fetched.index, revision))) for scope in scopes]
        return metadata_search(entries, request)

    return search


@pytest.fixture
def services() -> dict[str, BackendOperations]:
    """Provide one independent service per team root."""
    return {"red": provider(RED), "blue": provider(BLUE)}


def connect(services: dict[str, BackendOperations]) -> Connections:
    """Route the red and blue roots to their own connections."""
    return Connections(
        {
            name: Connection(backend=BackendStub(operations, RootAddressing(f"csp+team://space/{name}/")))
            for name, operations in services.items()
        }
    )


@pytest.mark.parametrize("batched", [(), ("red",), ("red", "blue")])
def test_file_batches_route_to_their_backend_with_single_file_fallback(
    services: dict[str, BackendOperations], batched: tuple[str, ...]
) -> None:
    """Each connection preserves its batch reader or falls back to its file reader."""
    originals = {name: response(store) for name, store in (("red", RED), ("blue", BLUE))}
    batches = {name: Mock(return_value=(original.files.get("CRAFT.md"),)) for name, original in originals.items()}
    for name in batched:
        services[name] = replace(services[name], fetch_files=batches[name], fetch_file=None)
    client = Client(connect(services), MemoryIndexState())
    for name, store in (("red", RED), ("blue", BLUE)):
        original = originals[name]
        uri = CraftUri(store, ID, original.index.default_revision_digest)
        manifest = inspect_manifest(original.files.get("craft_manifest.json"), uri.digest)
        assert list(client.fetch_files(uri, manifest, ("CRAFT.md",))) == [original.files.get("CRAFT.md")]
        if name in batched:
            batches[name].assert_called_once_with(uri, manifest, ("CRAFT.md",))
        else:
            services[name].fetch_file.assert_called_once_with(uri, "CRAFT.md")


def test_connections_work_across_sdk_boundaries(services: dict[str, BackendOperations]) -> None:
    """The routed backend serves verified clients and portable RPC contracts."""
    services["red"] = replace(services["red"], search=Mock(side_effect=_catalog_search(RED)))
    backend: Backend = connect(services)
    uri = URI
    assert Client(backend, MemoryIndexState()).fetch(uri).for_use().metadata.id == ID
    check_retrieval(backend, uri)
    check_rpc_reads(backend, uri, CraftUri(uri.store, OTHER_ID))
    services["blue"].fetch.assert_not_called()


@pytest.mark.parametrize(
    "operation",
    [
        "fetch",
        "fetch_file",
        "resolve",
        "list_crafts",
        "publish",
        "update",
        "deprecate",
        "revoke",
        "create_store",
        "update_store",
    ],
)
def test_point_operations_reach_only_the_owning_connection(
    services: dict[str, BackendOperations], operation: str
) -> None:
    """Each call reaches the one connection whose scope contains the store's identity."""
    fetched = response(RED)
    target = URI
    pinned = replace(target, digest=fetched.index.default_revision_digest)
    arguments = {
        "fetch": (target,),
        "fetch_file": (pinned, "CRAFT.md"),
        "resolve": (target.store,),
        "list_crafts": (CraftListRequest(target.store),),
        "publish": (target, fetched.files, None),
        "update": (target, fetched.files, fetched.index.digest, None),
        "deprecate": (target, LifecycleClear("Review complete"), fetched.index.digest),
        "revoke": (pinned, LifecycleClear("Review complete"), fetched.index.digest),
        "create_store": (target.store, store_metadata(RED), "private"),
        "update_store": (target.store, store_metadata(RED), {}),
    }
    getattr(connect(services).operations, operation)(*arguments[operation])
    selected = getattr(services["red"], operation)
    assert selected.call_count == 1
    received = selected.call_args.args[0]
    assert (received if operation in {"resolve", "create_store", "update_store"} else received.store) == target.store
    assert getattr(services["blue"], operation).call_count == 0


@pytest.mark.parametrize("root", ["csp+team://space/red/", "csp+team://space/", "csp+team://space/red/catalog/"])
def test_overlapping_scopes_fail_at_construction(services: dict[str, BackendOperations], root: str) -> None:
    """Equal or nested scopes would require a guess, so configuration fails."""
    connections = {
        "red": Connection(backend=BackendStub(services["red"], RootAddressing("csp+team://space/red/"))),
        "other": Connection(backend=BackendStub(services["blue"], RootAddressing(root))),
    }
    with pytest.raises(ValueError, match="overlapping"):
        Connections(connections)


def test_https_registration_aliases_cannot_hide_overlapping_credentials(services: dict[str, BackendOperations]) -> None:
    """Host, port and backend path aliases are compared before any operation runs."""

    def identity(store: StoreUri) -> StoreUri:
        """Compare this registered backend's repository paths without case."""
        return StoreUri(str(store).lower())

    connections = {
        name: Connection(backend=BackendStub(services["red"], UriPrefixAddressing(prefix, store_identity=identity)))
        for name, prefix in {
            "one": "csp+https://EXAMPLE.COM:443/team/",
            "two": "csp+https://example.com/team/",
        }.items()
    }
    with pytest.raises(ValueError, match="overlapping"):
        Connections(connections)
    assert services["red"].fetch.call_count == 0


def test_literal_scopes_do_not_apply_backend_path_equality(services: dict[str, BackendOperations]) -> None:
    """Disjoint path spellings can register independently."""
    canonical = UriPrefixAddressing("csp+https://example.com/Team/")
    lower = UriPrefixAddressing("csp+https://example.com/team/")
    connections = Connections(
        {
            "original": Connection(backend=BackendStub(services["red"], canonical)),
            "lower": Connection(backend=BackendStub(services["blue"], lower)),
        }
    )
    assert "csp+https://example.com/Team/" in connections.scope
    assert "csp+https://example.com/team/" in connections.scope


def test_https_scopes_keep_backend_identity_rules_separate() -> None:
    """GitHub-style path folding cannot change a case_sensitive HTTPS backend's identity."""
    git = StoreUri("csp+https://git.example/team/store")
    native = StoreUri("csp+https://api.example/Team/Store")
    operations = {"git": provider(git), "native": provider(native)}
    connections = Connections(
        {
            name: Connection(
                backend=BackendStub(
                    operations[name],
                    RootAddressing(root, schemes=frozenset({"csp+https"}), store_identity=identity),
                )
            )
            for name, root, identity in (
                ("git", "csp+https://git.example/", lambda store: StoreUri(str(store).lower())),
                ("native", "csp+https://api.example/", exact_store),
            )
        }
    )
    alias = StoreUri("CSP+HTTPS://GIT.EXAMPLE/Team/Store")
    assert connections.store_identity(alias) == alias
    assert connections.store_identity(native) == native
    assert connections.store_identity(StoreUri("csp+https://api.example/team/store")) != native
    Client(connections, MemoryIndexState()).fetch(CraftUri(alias, ID)).for_use()
    Client(connections, MemoryIndexState()).fetch(CraftUri(native, ID)).for_use()
    operations["git"].fetch.assert_called_once_with(CraftUri(git, ID))
    operations["native"].fetch.assert_called_once_with(CraftUri(native, ID))


@pytest.mark.parametrize("connections", [{}, {"": None}])
def test_connections_need_names(connections: dict) -> None:
    """An empty or unnamed configuration cannot route anything."""
    with pytest.raises(ValueError, match="nonempty names"):
        Connections(connections)


@pytest.mark.parametrize("root", ["csp+team://space/red", "csp+Team://space/", "team:/space/"])
def test_scope_prefixes_end_at_a_segment_boundary(services: dict[str, BackendOperations], root: str) -> None:
    """A partial segment would let one root match another root's sibling."""
    with pytest.raises(ValueError, match="invalid scope prefix"):
        Connections({"red": Connection(backend=BackendStub(services["red"], RootAddressing(root)))})


@pytest.mark.parametrize(
    ("store", "code"),
    [("csp+team://space/green/catalog", "InvalidParameter"), ("csp+other://space/red/catalog", "UnsupportedScheme")],
)
@pytest.mark.parametrize(
    "operation", ["fetch", "publish", "update", "deprecate", "revoke", "create_store", "update_store"]
)
def test_unrouted_stores_fail_before_any_call(
    services: dict[str, BackendOperations], store: str, code: str, operation: str
) -> None:
    """Routing failures contact no connection and are final."""
    fetched = response(RED)
    outside = CraftUri(StoreUri(store), ID)
    arguments = {
        "fetch": (outside,),
        "publish": (outside, fetched.files),
        "update": (outside, fetched.files, fetched.index.digest),
        "deprecate": (outside, LifecycleClear("Review complete"), fetched.index.digest),
        "revoke": (
            replace(outside, digest=fetched.index.default_revision_digest),
            LifecycleClear("Review complete"),
            fetched.index.digest,
        ),
        "create_store": (outside.store, store_metadata(RED), "private"),
        "update_store": (outside.store, store_metadata(RED), {}),
    }
    with pytest.raises(OperationError) as error:
        getattr(connect(services).operations, operation)(*arguments[operation])
    assert error.value.code == code
    assert error.value.reason == "backend_scope_mismatch"
    assert not error.value.retryable
    for operations in services.values():
        getattr(operations, operation).assert_not_called()


def test_writes_to_a_read_only_connection_are_confirmed_rejections(services: dict[str, BackendOperations]) -> None:
    """A capable connection elsewhere never receives a write for another connection's store."""
    services["red"] = replace(services["red"], publish=None)
    connections = connect(services)
    assert connections.operations.publish is not None
    with pytest.raises(OperationError) as error:
        connections.operations.publish(URI, response(RED).files)
    assert (error.value.code, error.value.retryable) == ("ReadOnly", False)
    services["blue"].publish.assert_not_called()


def test_submitted_write_failures_stay_retryable(services: dict[str, BackendOperations]) -> None:
    """Routing never retries or reclassifies a retryable failure from storage."""
    services["red"].publish.side_effect = UnavailableError("reply lost")
    with pytest.raises(OperationError) as error:
        connect(services).operations.publish(URI, response(RED).files)
    assert (error.value.code, error.value.retryable) == ("Unavailable", True)
    assert services["red"].publish.call_count == 1
    services["blue"].publish.assert_not_called()


def test_invalid_store_update_acknowledgement_survives_routing(services: dict[str, BackendOperations]) -> None:
    """Routing preserves malformed mutation responses for the verified consumer."""
    services["red"].update_store.return_value = {"unexpected": True}
    connections = connect(services)
    retired = Mock()
    client = Client(connections, MemoryIndexState(), invalid_ack=retired)
    metadata = store_metadata(RED)
    with pytest.raises(TransportError):
        client.store_updater.update(RED, metadata, store_metadata_digest(metadata))
    retired.assert_called_once_with()
    services["blue"].update_store.assert_not_called()


@pytest.mark.parametrize("capability", ["fetch_file", "resolve"])
def test_reads_missing_on_any_connection_stay_absent(services: dict[str, BackendOperations], capability: str) -> None:
    """Advertised reads succeed for every routable store."""
    services["red"] = replace(services["red"], **{capability: None})
    assert getattr(connect(services).operations, capability) is None


def test_fetch_scope_enters_only_connections_that_are_read(services: dict[str, BackendOperations]) -> None:
    """A read scope enters each routed connection's scope once, on first use, and unwinds it."""
    events = []

    @contextmanager
    def scope(name: str) -> Iterator[None]:
        events.append(f"enter {name}")
        try:
            yield
        finally:
            events.append(f"exit {name}")

    services["red"] = replace(services["red"], fetch_scope=lambda: scope("red"))
    services["blue"] = replace(services["blue"], fetch_scope=lambda: scope("blue"))
    connections = connect(services)
    assert connections.operations.fetch_scope is not None
    with connections.operations.fetch_scope():
        events.append("start")
        connections.operations.fetch(URI)
        with connections.operations.fetch_scope():
            connections.operations.fetch(URI)
        events.append("read")
    assert events == ["start", "enter red", "read", "exit red"]


def test_resolve_cannot_cross_registrations(services: dict[str, BackendOperations]) -> None:
    """Reject an out-of-scope response before contacting the owner of its URI."""
    services["red"].resolve.return_value = ResolveResult(store_metadata(BLUE))
    state = MemoryIndexState()
    client = Client(connect(services), state)
    with pytest.raises(InvalidDataError, match="outside the selected registration"):
        client.fetch(URI)
    services["red"].resolve.assert_called_once_with(RED)
    services["blue"].resolve.assert_not_called()
    services["red"].fetch.assert_not_called()
    assert state.get(RED, ID) is None


def test_search_keeps_relevance_across_connections_before_one_limit(services: dict[str, BackendOperations]) -> None:
    """A later connection's all-term result displaces an earlier partial result."""
    query = SearchQuery("bound retries")
    for name, description in (("blue", "Bound only"), ("red", "Bound retries")):
        original = services[name].search.return_value.hits[0]
        data = load(original.craft.raw, "search fixture")
        data["description"] = description
        candidate = SearchHit(parse_search_summary(dump(data)), (MetadataMatch("description", description),))
        services[name].search.return_value = SearchResult((candidate,))
    result = connect(services).operations.search(SearchRequest(query=query, stores=(BLUE, RED), limit=1))
    assert tuple(hit.craft.uri for hit in result.hits) == (URI,)
    assert result.skipped == (ResultLimit(),)
    assert result.errors == ()
    assert all(service.search.call_args.args[0].query == query for service in services.values())


def test_search_rejects_candidate_outside_literal_scope(services: dict[str, BackendOperations]) -> None:
    """A response may only claim a candidate in its own literal scope."""
    original = services["red"].search.return_value.hits[0]
    data = load(original.craft.raw, "search fixture")
    data["uri"] = str(CraftUri(StoreUri("csp+team://space/RED/catalog"), original.craft.uri.id))
    services["red"].search.return_value = SearchResult((replace(original, craft=parse_search_summary(dump(data))),))
    with pytest.raises(InvalidDataError, match="address scope"):
        connect(services).operations.search(SearchRequest(stores=(RED, BLUE)))


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("Unavailable", "Unavailable"),
        ("PermissionDenied", "PermissionDenied"),
        ("InvalidStoredData", "InvalidStoredData"),
    ],
)
@pytest.mark.parametrize("scoped", [False, True])
def test_search_keeps_successful_connections_when_another_fails(
    services: dict[str, BackendOperations], code: str, expected: str, *, scoped: bool
) -> None:
    """Safe failures retain successful results without revealing undiscovered locations."""
    services["blue"].search.side_effect = OperationError.from_code(code, "private diagnostic")
    result = connect(services).operations.search(SearchRequest(stores=(RED, BLUE) if scoped else None))
    assert tuple(hit.craft.uri for hit in result.hits) == (URI,)
    assert result.errors == (SearchFailure(expected, BLUE) if scoped else SearchFailure("Unavailable"),)


def test_search_reports_scoped_stores_on_connections_without_search(services: dict[str, BackendOperations]) -> None:
    """A requested store is never dropped silently because its connection cannot search."""
    services["blue"] = replace(services["blue"], search=None)
    connections = connect(services)
    assert connections.operations.search(SearchRequest(stores=(BLUE,))).errors == (SearchFailure("Unavailable", BLUE),)
    assert connections.operations.search(SearchRequest()).errors == (SearchFailure("Unavailable"),)


def test_search_does_not_mask_unexpected_errors(services: dict[str, BackendOperations]) -> None:
    """Programming and request errors cannot become an apparently complete search."""
    services["blue"].search.side_effect = InvalidParameterError("invalid request")
    with pytest.raises(OperationError, match="invalid request"):
        connect(services).operations.search(SearchRequest())


@pytest.mark.parametrize("scoped", [False, True])
def test_search_authentication_change_fails_call(services: dict[str, BackendOperations], *, scoped: bool) -> None:
    """An account switch cannot release results retained from another connection."""
    error = UnauthenticatedError("caller changed", reason=ErrorReason.AUTHENTICATION_CHANGED)
    services["blue"].search.side_effect = error
    with pytest.raises(OperationError) as caught:
        connect(services).operations.search(SearchRequest(stores=(RED, BLUE) if scoped else None))
    assert caught.value is error


def test_connections_cannot_return_another_scope(services: dict[str, BackendOperations]) -> None:
    """Each connection's results stay within the stores routed to it."""
    services["blue"].search.return_value = services["red"].search.return_value
    with pytest.raises(InvalidDataError, match="outside registered address scope"):
        connect(services).operations.search(SearchRequest())
    services["blue"].search_stores.return_value = (StoreSearchHit(RED),)
    with pytest.raises(InvalidDataError, match="outside registered address scope"):
        connect(services).operations.search_stores(StoreSearchRequest())


def test_store_search_skips_connections_outside_a_prefix(services: dict[str, BackendOperations]) -> None:
    """Connections rejecting a prefix as out of scope do not fail store search elsewhere."""
    services["blue"].search_stores.side_effect = scope_mismatch()
    request = StoreSearchRequest(store_uri_prefix="csp+team://space/red/")
    assert connect(services).operations.search_stores(request) == (StoreSearchHit(RED),)
    services["red"].search_stores.side_effect = scope_mismatch()
    with pytest.raises(OperationError) as error:
        connect(services).operations.search_stores(request)
    assert error.value.reason == "backend_scope_mismatch"
    with pytest.raises(OperationError) as error:
        connect(services).operations.search_stores(StoreSearchRequest(store_uri_prefix="csp+other://"))
    assert error.value.code == "UnsupportedScheme"


def test_store_search_has_one_sorted_limit(services: dict[str, BackendOperations]) -> None:
    """One bound applies across connections after merging their candidates."""
    assert connect(services).operations.search_stores(StoreSearchRequest(limit=1)) == (StoreSearchHit(BLUE),)
    assert connect(services).operations.search_stores(StoreSearchRequest()) == (
        StoreSearchHit(BLUE),
        StoreSearchHit(RED),
    )


def test_store_search_failures_are_not_reported_as_complete(services: dict[str, BackendOperations]) -> None:
    """The tuple store search contract propagates failures instead of concealing missing scope."""
    services["red"].search_stores.side_effect = UnavailableError("private diagnostic")
    with pytest.raises(OperationError, match="private diagnostic"):
        connect(services).operations.search_stores(StoreSearchRequest())


def test_scheme_addressing_scope_covers_each_scheme() -> None:
    """Scheme-only backends route every location under their schemes."""
    assert UriPrefixAddressing("csp+demo://", "csp+team://").scope == frozenset({"csp+demo://", "csp+team://"})


def test_scheme_addressing_routes_uppercase_scheme_without_rewriting_request() -> None:
    """Default identity comparison and route selection accept the same scheme aliases."""
    operations = provider(RED)
    connections = Connections({"team": Connection(backend=BackendStub(operations, UriPrefixAddressing("csp+team://")))})
    alias = CraftUri(StoreUri("csp+TEAM://space/red/catalog"), ID)
    fetched = connections.operations.fetch(alias)
    assert fetched.uri == alias
    operations.fetch.assert_called_once_with(alias)


def test_stdio_backends_join_connections(services: dict[str, BackendOperations]) -> None:
    """A stdio backend routes beside in-process connections and is retired when its context exits."""
    command = (sys.executable, str(Path(__file__).parents[1] / "fixtures/read_only_backend.py"))
    remote_uri = CraftUri(StoreUri("csp+demo://example/store"), ID)
    with open_stdio(StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=command)) as remote:
        local = Connection(backend=BackendStub(services["red"], RootAddressing("csp+team://space/red/")))
        connections = Connections({"remote": Connection(backend=remote, retire=remote.close), "red": local})
        client = Client(connections, MemoryIndexState(), invalid_ack=connections.retire)
        assert client.fetch(remote_uri).for_use().metadata.id == ID
        assert client.fetch(URI).for_use().metadata.id == ID
        check_rpc_reads(connections, remote_uri, CraftUri(remote_uri.store, OTHER_ID))
        assert remote.operations.publish is None
        assert client.publisher is not None
    with pytest.raises(OperationError):
        remote.operations.fetch(remote_uri)


@dataclass(frozen=True)
class MethodAddressing:
    """Expose the identity rule as a bound method, a new object on every access."""

    root: str
    schemes: frozenset[str] = frozenset({"csp+team"})

    @property
    def scope(self) -> frozenset[str]:
        """Declare the configured root as the only scope prefix."""
        return frozenset({self.root})

    @property
    def store_identity(self) -> StoreIdentity:
        """Return this policy's comparison method."""
        return self.canonical

    def canonical(self, store: StoreUri) -> StoreUri:
        """Compare team locations without case."""
        return team_identity(store)

    def validate_store(self, store: StoreUri) -> None:
        """Reject locations outside the configured root."""
        if not str(self.canonical(store)).startswith(self.root):
            raise scope_mismatch()


def test_identity_rules_may_be_bound_methods(services: dict[str, BackendOperations]) -> None:
    """Rules compare by equality, so a method read twice is still one rule."""
    shared = MethodAddressing("csp+team://space/")
    connections = Connections({"red": Connection(backend=BackendStub(services["red"], shared))})
    assert connections.operations.fetch(URI).uri == URI
    separate = Connections(
        {
            "red": Connection(backend=BackendStub(services["red"], MethodAddressing("csp+team://space/red/"))),
            "blue": Connection(backend=BackendStub(services["blue"], MethodAddressing("csp+team://space/blue/"))),
        }
    )
    assert separate.operations.fetch(URI).uri == URI
    assert separate.operations.fetch(CraftUri(BLUE, ID)).uri.store == BLUE


def test_nested_connections_compose_per_scheme(services: dict[str, BackendOperations]) -> None:
    """Compositions mixing identity families still combine when each scheme keeps one rule."""
    demo = provider(StoreUri("csp+demo://example/store"))

    def inner(name: str, root: str, demo_root: str) -> Connection:
        return Connection(
            backend=Connections(
                {
                    name: Connection(backend=BackendStub(services[name], RootAddressing(root))),
                    "demo": Connection(
                        backend=BackendStub(demo, RootAddressing(demo_root, schemes=frozenset({"csp+demo"})))
                    ),
                }
            )
        )

    outer = Connections(
        {
            "a": inner("red", "csp+team://space/red/", "csp+demo://example/"),
            "b": inner("blue", "csp+team://space/blue/", "csp+demo://other/"),
        }
    )
    assert outer.operations.fetch(CraftUri(BLUE, ID)).uri.store.scheme == "csp+team"
    services["blue"].fetch.assert_called_once()


def test_file_links_follow_the_owning_connection(services: dict[str, BackendOperations]) -> None:
    """A connection without links keeps inline delivery while another issues links."""
    fetched = response(RED)
    file = fetched.files.get("CRAFT.md")
    link = Mock(return_value=None)
    services["red"] = replace(services["red"], file_link=link)
    connections = connect(services)
    assert connections.operations.file_link is not None
    pinned = CraftUri(RED, ID, fetched.index.default_revision_digest)
    assert connections.operations.file_link(pinned, file) is None
    link.assert_called_once_with(pinned, file, allow_small=False)
    assert connections.operations.file_link(CraftUri(BLUE, ID, fetched.index.default_revision_digest), file) is None
    assert link.call_count == 1


def test_store_search_under_a_connection_that_cannot_list_fails(services: dict[str, BackendOperations]) -> None:
    """A prefix inside a non-listing connection's scope never reads as an empty result."""
    services["blue"] = replace(services["blue"], search_stores=None)
    connections = connect(services)
    with pytest.raises(OperationError) as error:
        connections.operations.search_stores(StoreSearchRequest(store_uri_prefix="csp+team://space/blue/"))
    assert error.value.code == "Unavailable"
    assert connections.operations.search_stores(StoreSearchRequest(store_uri_prefix="csp+team://space/red/")) == (
        StoreSearchHit(RED),
    )


@pytest.mark.parametrize("other", ["csp+file:///srv/team", "csp+file:///srv/Team/child"])
def test_exact_nonlisting_store_does_not_block_child_search(other: str) -> None:
    """An exact registration outside the literal prefix cannot hide another store."""
    child = StoreUri("csp+file:///srv/team/child")
    other_store = StoreUri(other)
    listing = provider(child)
    listing.search_stores.side_effect = lambda request: (
        (StoreSearchHit(child),) if str(child).startswith(request.store_uri_prefix or "") else ()
    )
    connections = Connections(
        {
            "parent": Connection(
                backend=BackendStub(replace(provider(other_store), search_stores=None), StoreAddressing(other_store))
            ),
            "child": Connection(backend=BackendStub(listing, StoreAddressing(child))),
        }
    )
    assert connections.operations.search_stores(StoreSearchRequest(store_uri_prefix=str(child))) == (
        StoreSearchHit(child),
    )
    for prefix in ("csp+file:///srv/", str(other_store)):
        with pytest.raises(OperationError) as error:
            connections.operations.search_stores(StoreSearchRequest(store_uri_prefix=prefix))
        assert error.value.code == "Unavailable"


def test_retire_ends_only_the_connection_that_wrote(services: dict[str, BackendOperations]) -> None:
    """An unverifiable write retires its own session and leaves other connections open."""
    retired: list[str] = []
    connections = Connections(
        {
            name: Connection(
                backend=BackendStub(operations, RootAddressing(f"csp+team://space/{name}/")),
                retire=lambda name=name: retired.append(name),
            )
            for name, operations in services.items()
        }
    )
    services["red"].publish.side_effect = RuntimeError("reply lost")
    client = Client(connections, MemoryIndexState(), invalid_ack=connections.retire)
    assert client.publisher is not None
    with pytest.raises(OperationError):
        client.publisher.publish(URI, response(RED).files)
    assert retired == ["red"]
    with pytest.raises(OperationError):
        client.publisher.publish(CraftUri(StoreUri("csp+team://space/green/catalog"), ID), response(RED).files)
    assert retired == ["red"]
