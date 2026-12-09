"""Scheme identity across consumer state, shared validation and RPC boundaries."""

from dataclasses import replace
from io import BytesIO
from json import loads
from pathlib import Path

import pytest
from helpers import (
    ID,
    LATER,
    BackendStub,
    fetch_projection,
    file_responses,
    file_store_snapshot,
    raises_cause,
    registration,
    response,
    store_metadata,
)
from test_rpc_client import fixture_peer, resolution

from csp_sdk.backend import (
    BackendOperations,
    FetchResult,
    ResolveResult,
    SearchRequest,
    SearchResult,
    StoreAudience,
    StoreSearchHit,
    StoreSearchRequest,
    UriPrefixAddressing,
)
from csp_sdk.backend.search import SearchFailure, SearchHit
from csp_sdk.backend.validation import validate_fetch_result, validate_search_result, validate_store_search
from csp_sdk.client import Client, MemoryIndexState, connect_stdio
from csp_sdk.client.state import FileIndexState
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model.catalog import parse_search_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.index import parse_index
from csp_sdk.model.revision import File, catalog_entry, verify_revision
from csp_sdk.model.store import validate_store
from csp_sdk.rpc.dispatch import INVALID_PARAMS, Dispatcher, RpcError, dispatch_line
from csp_sdk.rpc.wire import decode_fetch, decode_mutation, decode_resolve, encode_publication
from csp_sdk.server import serve_streams
from csp_sdk.testing import check_retrieval, check_search
from csp_sdk.toolbox.file_store import FileStoreReader

STORE = StoreUri("csp+demo://alice/store")
ALIAS = StoreUri("csp+demo://Alice/Store")
URI = CraftUri(STORE, ID)
ALIAS_URI = CraftUri(ALIAS, ID)


def identity(store: StoreUri) -> StoreUri:
    """Model an application-selected policy without interpreting unknown schemes."""
    return StoreUri(str(store).lower()) if store.scheme == "csp+demo" else store


def resolve_alias(store: StoreUri) -> ResolveResult:
    """Return the canonical store spelling from the fixture backend."""
    return ResolveResult(store_metadata(identity(store)))


def test_confirmation_rejects_a_second_rewrite() -> None:
    """A fixed-point failure must leave the identity and freshness state untouched."""
    calls = []

    def resolve(store: StoreUri) -> ResolveResult:
        calls.append(store)
        return ResolveResult(store_metadata(STORE if store == ALIAS else ALIAS))

    state = MemoryIndexState()
    client = Client(
        BackendStub(
            BackendOperations(fetch=lambda _: pytest.fail("unexpected fetch"), resolve=resolve),
            UriPrefixAddressing("csp+demo://"),
        ),
        state,
    )
    with pytest.raises(InvalidDataError, match="changed on confirmation"):
        client.fetch(ALIAS_URI)
    assert calls == [ALIAS, STORE]
    assert state.get(STORE, ID) is None
    assert client.store_resolver.known_store(ALIAS) == ALIAS


def test_aliases_share_revocation_and_rollback_state() -> None:
    """A held alias revision observes revocation learned through another spelling."""
    latest = response(STORE)
    state = MemoryIndexState()
    client = Client(
        BackendStub(
            operations=BackendOperations(fetch=lambda _: latest, resolve=resolve_alias),
            addressing=UriPrefixAddressing("csp+demo://", store_identity=identity),
        ),
        state,
    )
    held = client.fetch(ALIAS_URI)
    assert held.uri == URI
    assert held.index.raw == latest.index.raw
    latest = response(STORE, LATER, revoked=True)
    client.fetch(URI)
    with raises_cause("revoked"):
        held.for_use()
    assert state.get(ALIAS, ID) is None
    assert state.get(STORE, ID) is not None
    latest = response(STORE)
    with pytest.raises(InvalidDataError, match="rolled back"):
        client.fetch(ALIAS_URI)
    assert state.get(STORE, ID).updated_at == LATER


def test_exact_policy_and_distinct_stores_remain_separate() -> None:
    """A case-sensitive backend can resolve two differently cased stores independently."""
    state = MemoryIndexState()
    calls = []

    def resolve(store: StoreUri) -> ResolveResult:
        calls.append(store)
        return ResolveResult(store_metadata(store))

    client = Client(
        BackendStub(
            BackendOperations(fetch=lambda uri: response(uri.store), resolve=resolve),
            UriPrefixAddressing("csp+demo://"),
        ),
        state,
    )
    assert client.fetch(ALIAS_URI).uri == ALIAS_URI
    assert client.fetch(URI).uri == URI
    assert calls == [ALIAS, STORE]
    assert state.get(ALIAS, ID) is not None
    assert state.get(STORE, ID) is not None
    shared = MemoryIndexState()
    shared.accept(STORE, response(STORE).index)
    assert shared.get(StoreUri("csp+demo://other/store"), ID) is None
    opaque = StoreUri("csp+custom://Alice/Store")
    shared.accept(opaque, response(opaque).index)
    assert shared.get(StoreUri("csp+custom://alice/store"), ID) is None


def test_disk_keys_keep_distinct_canonical_uris_separate(tmp_path: Path) -> None:
    """Persistent state distinguishes case and characters that previously collided."""
    stores = (
        StoreUri("csp+https://example.com/team/Work"),
        StoreUri("csp+https://example.com/team/work"),
        StoreUri("csp+https://example.com/team_work"),
    )
    state = FileIndexState(tmp_path)
    for store in stores:
        state.accept(store, response(store).index)
    state.mark_deleted(stores[0], ID)
    state = FileIndexState(tmp_path)
    assert state.is_deleted(stores[0], ID)
    assert all(state.get(store, ID) is not None and not state.is_deleted(store, ID) for store in stores[1:])


@pytest.mark.parametrize("suffix", [".json", ".deleted"])
def test_unsupported_disk_key_blocks_use_until_state_is_transferred(tmp_path: Path, suffix: str) -> None:
    """An unsupported record cannot silently reset a freshness floor or a terminal deletion."""
    store = StoreUri("csp+https://example.com/team/work")
    legacy = tmp_path / "csp_https___example.com_team_work" / f"{ID}{suffix}"
    legacy.parent.mkdir()
    later = response(store, LATER).index
    legacy.write_bytes(later.raw if suffix == ".json" else b"")
    state = FileIndexState(tmp_path)
    with pytest.raises(InvalidDataError, match="Unsupported index state directory"):
        state.get(store, ID)
    with pytest.raises(InvalidDataError, match="Unsupported index state directory"):
        state.is_deleted(store, ID)
    with pytest.raises(InvalidDataError, match="Unsupported index state directory"):
        state.accept(store, response(store).index)
    (current,) = (path for path in tmp_path.iterdir() if path != legacy.parent)
    legacy.rename(current / legacy.name)
    if suffix == ".deleted":
        assert state.is_deleted(store, ID)
    else:
        with pytest.raises(InvalidDataError, match="rolled back"):
            state.accept(store, response(store).index)
        assert state.get(store, ID) == later


def test_source_alias_rejected_before_publication() -> None:
    """Same-store source aliases cannot reach the mutation operation."""
    fetched = response(STORE)
    calls = []

    def publish(*args: object) -> None:
        calls.append(args)
        raise AssertionError("unexpected write")

    client = Client(
        BackendStub(
            operations=BackendOperations(fetch=lambda _: fetched, publish=publish, resolve=resolve_alias),
            addressing=UriPrefixAddressing("csp+demo://", store_identity=identity),
        ),
        MemoryIndexState(),
    )
    source = CraftUri(ALIAS, ID, fetched.index.default_revision_digest)
    with raises_cause("another store") as error:
        client.publisher.publish(URI, fetched.files, source)
    assert not error.value.retryable
    assert not calls


def hit(store: StoreUri) -> SearchHit:
    """Build a search summary from independently hashed fixture files."""
    fetched = response(store)
    revision = verify_revision(fetched.files, fetched.index.default_revision_digest)
    data = catalog_entry(str(store), fetched.index, revision)
    del data["default_revision_revoked"]
    data["deprecated"] = False
    return SearchHit(parse_search_summary(dump(data)))


def test_search_scope_duplicates_and_failures_use_same_policy() -> None:
    """Canonical scope accepts aliases but duplicate identities and conflicting failures fail."""
    request = SearchRequest(stores=(ALIAS,))
    result = SearchResult((hit(STORE),))
    assert (
        validate_search_result(
            request, result, addressing=UriPrefixAddressing(f"{STORE.scheme}://", store_identity=identity)
        )
        is result
    )
    for invalid in (
        SearchResult((hit(STORE), hit(ALIAS))),
        SearchResult(result.hits, errors=(SearchFailure("Unavailable", ALIAS),)),
    ):
        with pytest.raises(InvalidDataError):
            validate_search_result(
                request, invalid, addressing=UriPrefixAddressing(f"{STORE.scheme}://", store_identity=identity)
            )
    with pytest.raises(InvalidDataError, match="scope"):
        validate_search_result(
            SearchRequest(stores=(StoreUri("csp+demo://other/store"),)),
            result,
            addressing=UriPrefixAddressing(f"{STORE.scheme}://", store_identity=identity),
        )
    with pytest.raises(InvalidDataError, match="duplicate"):
        validate_store_search(
            StoreSearchRequest(),
            (StoreSearchHit(STORE), StoreSearchHit(ALIAS)),
            addressing=UriPrefixAddressing(f"{STORE.scheme}://", store_identity=identity),
        )


def test_search_validates_addresses_before_deriving_opaque_comparison_keys() -> None:
    """Comparison keys need not themselves be routable backend addresses."""
    policy = UriPrefixAddressing(
        "csp+demo://", store_identity=lambda store: StoreUri("csp+key://tenant/store") if store == STORE else store
    )
    result = SearchResult((hit(STORE),))
    assert validate_search_result(SearchRequest(stores=(STORE,)), result, addressing=policy) is result


@pytest.mark.parametrize("method", ["index", "indices"])
def test_file_reader_rejects_source_alias_without_changing_bytes(method: str) -> None:
    """The shared file reader enforces the configured scheme policy on stored indices."""
    snapshot, fetched = file_store_snapshot()
    data = fetched.index.document()
    data["revisions"][fetched.index.default_revision_digest]["source"] = (
        f"csp+demo://Example/Store#{ID}@{fetched.index.default_revision_digest}"
    )
    path = f".csp_store/crafts/{ID}/craft_index.json"
    snapshot.files[path] = replace(snapshot.files[path], content=dump(data))
    reader = FileStoreReader(fetched.uri.store, lambda: snapshot.entries, snapshot.read, store_identity=identity)
    with raises_cause("another store") as error:
        getattr(reader, method)(*([ID] if method == "index" else []))
    assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "craft_index"}}


def test_rpc_decoding_rejects_source_aliases() -> None:
    """Fetch and mutation index reconstruction apply scheme identity checks."""
    fetched = response(STORE, source=CraftUri(ALIAS, ID, response().index.default_revision_digest))
    projection = fetch_projection(fetched)
    index = fetched.index.document()
    with pytest.raises(InvalidDataError, match="another store"):
        decode_mutation({"craft": {"index": index, "index_digest": fetched.index.digest}}, URI, store_identity=identity)
    with pytest.raises(InvalidDataError, match="another store"):
        decode_fetch(projection, URI, lambda _, path: fetched.files.get(path), store_identity=identity)
    assert decode_resolve(resolution(response(STORE)))


def test_rpc_server_applies_local_policy_to_results() -> None:
    """Server result validation accepts equivalent metadata and response addresses."""
    fetched = response(STORE)
    content = b"Example asset."
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(
                fetch=lambda _: fetched,
                fetch_file=lambda _uri, path: File(path, content),
                resolve=lambda _: ResolveResult(store_metadata(fetched.uri.store), StoreAudience(scope="personal")),
            ),
            addressing=UriPrefixAddressing("csp+demo://", store_identity=identity),
        )
    )
    assert dispatcher.call("stores/resolve", {"store_uri": str(ALIAS)})["store"]["metadata"]["uri"] == str(STORE)
    assert (
        dispatcher.call("crafts/fetch", {"craft_uri": str(ALIAS_URI)})["craft"]["revision"]["digest"]
        == fetched.index.default_revision_digest
    )
    pinned = f"{ALIAS_URI}@{fetched.index.default_revision_digest}"
    path = "references/example.md"
    assert dispatcher.call("crafts/assets/fetch", {"craft_uri": pinned, "path": path}) == {
        "asset": {"size": len(content), "text": content.decode()}
    }


def test_stdio_confirms_alias_before_fetching_and_keying_state(tmp_path: Path) -> None:
    """A real subprocess returns canonical metadata for an alias request."""
    fetched = response(STORE)
    mode = fixture_peer(
        tmp_path,
        {
            "stores/resolve": resolution(fetched),
            "crafts/fetch": fetch_projection(fetched),
            "crafts/assets/fetch": file_responses(fetched.files),
        },
    )
    state = MemoryIndexState()
    with connect_stdio(
        {
            "demo": replace(
                registration(tmp_path, mode), addressing=UriPrefixAddressing("csp+demo://", store_identity=identity)
            )
        },
        state,
    ) as client:
        held = client.fetch(ALIAS_URI)
        assert held.for_use().digest == fetched.index.default_revision_digest
    sent = [loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    assert [request["params"] for request in sent[1:4]] == [
        {"store_uri": str(ALIAS)},
        {"store_uri": str(STORE)},
        {"craft_uri": str(URI)},
    ]
    assert state.get(STORE, ID) is not None
    assert state.get(ALIAS, ID) is None


def test_upstream_alias_revocation_reaches_existing_copy() -> None:
    """A retained downstream copy consults the same upstream identity as direct fetches."""
    upstream = StoreUri("csp+demo://upstream/store")
    alias = StoreUri("csp+demo://Upstream/Store")
    latest = response(upstream)
    source = CraftUri(alias, ID, latest.index.default_revision_digest)
    copied = response(STORE, source=source)

    def fetch(uri: CraftUri) -> FetchResult:
        result = latest if identity(uri.store) == upstream else copied
        return replace(result, uri=CraftUri(result.uri.store, uri.id, uri.digest))

    client = Client(
        BackendStub(
            operations=BackendOperations(fetch=fetch, resolve=resolve_alias),
            addressing=UriPrefixAddressing("csp+demo://", store_identity=identity),
        ),
        MemoryIndexState(),
        trusted_stores=(upstream, alias),
    )
    held = client.fetch(URI)
    assert held.upstream == "clear"
    latest = response(upstream, LATER, revoked=True)
    client.fetch(CraftUri(upstream, ID))
    with raises_cause("revoked"):
        held.for_use()


def test_rpc_source_alias_is_rejected_before_backend_write() -> None:
    """Server-side scheme checks apply before invoking a publication operation."""
    fetched = response(STORE)
    calls = []

    def publish(*args: object) -> None:
        calls.append(args)
        raise AssertionError("unexpected write")

    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(
                fetch=lambda _: fetched,
                resolve=lambda _: ResolveResult(store_metadata(fetched.uri.store), StoreAudience(scope="personal")),
                publish=publish,
            ),
            addressing=UriPrefixAddressing("csp+demo://", store_identity=identity),
        )
    )
    with pytest.raises(RpcError) as error:
        dispatcher.call(
            "crafts/publish",
            {
                "craft_uri": str(URI),
                **encode_publication(fetched.files),
                "source_craft_uri": f"{ALIAS_URI}@{fetched.index.default_revision_digest}",
            },
        )
    assert error.value.code == INVALID_PARAMS
    assert error.value.data == {"reason": "source_store_mismatch", "parameter": "/source_craft_uri"}
    assert not calls


def test_server_binding_supplies_policy_and_rejects_conflicting_configuration() -> None:
    """One trusted binding determines both routing scheme and response equality."""
    fetched = response(STORE)
    operations = BackendOperations(
        fetch=lambda _: fetched,
        resolve=lambda _: ResolveResult(store_metadata(fetched.uri.store), StoreAudience(scope="personal")),
    )
    binding = BackendStub(operations=operations, addressing=UriPrefixAddressing("csp+demo://", store_identity=identity))
    dispatcher = Dispatcher(binding)
    assert dispatcher.call("stores/resolve", {"store_uri": str(ALIAS)})["store"]["metadata"]["uri"] == str(STORE)
    with pytest.raises(TypeError, match="positional argument"):
        Dispatcher(binding, "other")
    with pytest.raises(TypeError, match="store_identity"):
        Dispatcher(binding, store_identity=lambda store: store)
    request = dump({"jsonrpc": "2.0", "id": 1, "method": "stores/resolve", "params": {"store_uri": str(ALIAS)}}) + b"\n"
    output = BytesIO()
    serve_streams(binding, BytesIO(request), output)
    assert b'"result"' in output.getvalue()


def test_shared_storage_uses_canonical_keys_for_independent_bound_clients() -> None:
    """Clients with the same binding share observations without configuring storage."""
    latest = response(STORE)
    binding = BackendStub(
        operations=BackendOperations(fetch=lambda _: latest, resolve=resolve_alias),
        addressing=UriPrefixAddressing("csp+demo://", store_identity=identity),
    )
    storage = MemoryIndexState()
    first, second = Client(binding, storage), Client(binding, storage)
    held = first.fetch(ALIAS_URI)
    latest = response(STORE, LATER, revoked=True)
    second.fetch(URI)
    with raises_cause("revoked"):
        held.for_use()
    assert storage.get(STORE, ID).updated_at == LATER
    assert storage.get(ALIAS, ID) is None
    assert not hasattr(storage, "store_identity")


@pytest.mark.parametrize("persistent", [False, True])
def test_https_aliases_cannot_reset_lifecycle_history(tmp_path: Path, *, persistent: bool) -> None:
    """Alias spelling cannot hide a remembered revocation or accept a rollback."""
    canonical = StoreUri("csp+https://example.com/team/store")
    alias = StoreUri("CSP+HTTPS://EXAMPLE.COM:443/team/%73tore")
    storage = FileIndexState(tmp_path) if persistent else MemoryIndexState()
    old = response(canonical).index
    revoked = response(canonical, LATER, revoked=True).index
    storage.accept(canonical, old)
    storage.accept(alias, revoked)
    if persistent:
        storage = FileIndexState(tmp_path)
    with pytest.raises(InvalidDataError):
        storage.accept(canonical, old)
    assert storage.get(canonical, ID) == revoked
    assert storage.get(alias, ID) == revoked


def test_multiple_schemes_share_state_and_server_validation() -> None:
    """Two local address forms use one backend and freshness history."""
    alias = StoreUri("csp+demo+https://example/alice/store")

    def key(store: StoreUri) -> StoreUri:
        return STORE if store in (STORE, alias) else store

    latest = response(STORE)
    policy = UriPrefixAddressing("csp+demo://", "csp+demo+https://", store_identity=key)
    binding = BackendStub(
        operations=BackendOperations(
            fetch=lambda _: latest,
            resolve=lambda _: ResolveResult(store_metadata(latest.uri.store), StoreAudience(scope="personal")),
        ),
        addressing=policy,
    )
    client = Client(binding, MemoryIndexState())
    held = client.fetch(CraftUri(alias, ID))
    dispatcher = Dispatcher(binding)
    assert dispatcher.call("stores/resolve", {"store_uri": str(alias)})["store"]["audience"] == {"scope": "personal"}
    latest = response(STORE, LATER, revoked=True)
    client.fetch(URI)
    with raises_cause("revoked"):
        held.for_use()
    with raises_cause("matching trusted registration"):
        client.fetch(CraftUri(StoreUri("csp+other://alice/store"), ID))


def test_stdio_accepts_all_locally_registered_schemes(tmp_path: Path) -> None:
    """A real peer receives requests under both registered address forms."""
    alias = StoreUri("csp+demo+https://example/alice/store")
    fetched = response(STORE)
    mode = fixture_peer(
        tmp_path,
        {
            "stores/resolve": resolution(fetched),
            "crafts/fetch": fetch_projection(fetched),
            "crafts/assets/fetch": file_responses(fetched.files),
        },
    )
    policy = UriPrefixAddressing(
        "csp+demo://", "csp+demo+https://", store_identity=lambda store: STORE if store == alias else store
    )
    registered = replace(registration(tmp_path, mode), addressing=policy)
    with connect_stdio({"demo": registered}, MemoryIndexState()) as client:
        assert client.fetch(URI).for_use().digest == client.fetch(CraftUri(alias, ID)).for_use().digest


def test_backend_specific_scope_rejects_before_operations_and_checks_results() -> None:
    """Backend scope can describe tenants without a universal SDK host model."""
    outside = StoreUri("csp+demo://other/store")

    class TenantAddressing(UriPrefixAddressing):
        def validate_store(self, store: StoreUri) -> None:
            """Restrict this backend instance to one tenant."""
            super().validate_store(store)
            if store != STORE:
                raise InvalidParameterError("store is outside this tenant")

    calls = []
    policy = TenantAddressing("csp+demo://")
    backend = BackendStub(
        operations=BackendOperations(
            fetch=calls.append,
            search=calls.append,
            search_stores=lambda _: (StoreSearchHit(outside),),
        ),
        addressing=policy,
    )
    client = Client(backend, MemoryIndexState())
    with raises_cause("outside this tenant"):
        client.fetch(CraftUri(outside, ID))
    with raises_cause("outside this tenant"):
        client.search.search(SearchRequest(stores=(outside,)))
    with raises_cause("outside this tenant"):
        check_retrieval(backend, CraftUri(outside, ID))
    with raises_cause("outside this tenant"):
        check_search(backend, SearchRequest(stores=(outside,)), ())
    assert calls == []
    with pytest.raises(InvalidDataError, match="address scope"):
        client.store_search.search()


def _rejecting_identity(store: StoreUri) -> StoreUri:
    if "bad" in str(store):
        raise InvalidParameterError("invalid", reason=ErrorReason.INVALID_STORE_URI)
    return store


def test_rejected_stored_locations_are_invalid_stored_data() -> None:
    """A policy rejecting a stored location reports corrupt data, never a caller parameter error."""
    bad = StoreUri("csp+demo://bad/store")
    with pytest.raises(InvalidDataError):
        validate_store(store_metadata(bad), STORE, store_identity=_rejecting_identity)
    indexed = response(STORE, source=CraftUri(bad, ID, response().index.default_revision_digest))
    with pytest.raises(InvalidDataError, match="source"):
        parse_index(indexed.index.raw, STORE, ID, store_identity=_rejecting_identity)


@pytest.mark.parametrize("method", ["crafts/fetch", "crafts/search", "stores/search"])
def test_rejected_returned_locations_are_invalid_stored_data(method: str) -> None:
    """Returned locations cannot turn valid requests into caller parameter errors."""
    bad = StoreUri("csp+demo://bad/store")
    fetched = response(STORE)
    returned = replace(fetched, uri=CraftUri(bad, ID))
    policy = UriPrefixAddressing("csp+demo://", store_identity=_rejecting_identity)
    operations = BackendOperations(
        fetch=lambda _: returned,
        resolve=lambda _: ResolveResult(store_metadata(fetched.uri.store), StoreAudience(scope="personal")),
        search=lambda _: SearchResult((hit(bad),)),
        search_stores=lambda _: (StoreSearchHit(bad),),
    )
    validations = {
        "crafts/fetch": lambda: validate_fetch_result(URI, returned, store_identity=_rejecting_identity),
        "crafts/search": lambda: validate_search_result(SearchRequest(), SearchResult((hit(bad),)), addressing=policy),
        "stores/search": lambda: validate_store_search(StoreSearchRequest(), (StoreSearchHit(bad),), addressing=policy),
    }
    with pytest.raises(InvalidDataError, match="stored location"):
        validations[method]()
    dispatcher = Dispatcher(BackendStub(operations=operations, addressing=policy))
    result = dispatch_line(
        dispatcher,
        dump(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": {"craft_uri": str(URI)} if method == "crafts/fetch" else {},
            }
        ),
    )
    assert result["error"]["code"] == (-32603 if method == "stores/search" else 1008)


class _ValueErrorAddressing:
    """Reject out-of-scope stores with an exception type the protocol does not prescribe."""

    schemes = frozenset({"csp+demo"})
    store_identity = staticmethod(lambda store: store)

    def validate_store(self, store: StoreUri) -> None:
        if store != STORE:
            raise ValueError("outside configured tenants")


def test_any_policy_rejection_is_an_invalid_params_error() -> None:
    """Out-of-scope stores are parameter errors whatever exception the policy raises."""
    fetched = response(STORE)
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(
                fetch=lambda _: fetched,
                resolve=lambda _: ResolveResult(store_metadata(fetched.uri.store), StoreAudience(scope="personal")),
            ),
            addressing=_ValueErrorAddressing(),
        )
    )
    with pytest.raises(RpcError) as error:
        dispatcher.call("stores/resolve", {"store_uri": "csp+demo://bob/store"})
    assert error.value.code == INVALID_PARAMS
    assert error.value.data["reason"] == "backend_scope_mismatch"
