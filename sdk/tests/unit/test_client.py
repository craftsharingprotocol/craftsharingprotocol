"""Verified client operations against independent in-memory backend operations."""

from dataclasses import replace

import pytest
from helpers import ID, LATER, STAMP, STORE, URI, BackendStub, build_revision, response
from test_publication_ack import replacement

from csp_sdk.backend import (
    BackendOperations,
    FetchResult,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    SearchRequest,
    SearchResult,
    UriPrefixAddressing,
)
from csp_sdk.backend.search import SearchHit
from csp_sdk.client import Client
from csp_sdk.client.state import MemoryIndexState
from csp_sdk.errors import OperationError, PermissionDeniedError
from csp_sdk.model import Deprecation, Revocation, UserUri, encode_index
from csp_sdk.model.catalog import parse_summary, search_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from csp_sdk.model.revision import File, RevisionFiles, catalog_entry, verify_revision


class Reader:
    """Serve supplied responses by store, including their deliberate faults."""

    def __init__(self, *responses: FetchResult) -> None:
        self.responses = {r.uri.store: r for r in responses}

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Return the selected store response with the requested address."""
        if uri.store not in self.responses:
            raise PermissionDeniedError("not accessible")
        return replace(self.responses[uri.store], uri=uri)


def test_optional_operations_are_absent() -> None:
    """Keep omitted capabilities absent while retrieval remains usable."""
    client = Client(
        BackendStub(BackendOperations(fetch=Reader(response()).fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
    )
    assert client.publisher is None
    assert client.updater is None
    assert client.deprecator is None
    assert client.revoker is None
    assert client.search is None
    assert client.fetch(URI).for_use().metadata.id == ID


@pytest.mark.parametrize(
    ("fault", "error_type"),
    [
        ("identity", InvalidDataError),
        ("index", InvalidDataError),
        ("files", IntegrityError),
        ("unlisted", InvalidDataError),
    ],
)
def test_fetch_verifies_backend_results(fault: str, error_type: type[CspError]) -> None:
    """Reject hostile backend identity, publication, or integrity results."""
    item = response()
    uri = URI
    if fault == "identity":
        item = replace(item, uri=CraftUri(StoreUri("csp+https://github.com/mallory/store"), ID))
    if fault == "index":
        item = replace(
            item, index=replace(item.index, raw=item.index.raw.replace(ID.encode(), new_craft_id().encode()))
        )
    if fault == "files":
        item = replace(item, files=RevisionFiles((*item.files.files, File("unexpected", b"x"))))
    if fault == "unlisted":
        uri = CraftUri(STORE, ID, "sha256:" + "0" * 64)
    with pytest.raises(error_type):
        Client(
            BackendStub(BackendOperations(fetch=lambda _uri: item), addressing=UriPrefixAddressing("csp+https://")),
            MemoryIndexState(),
        ).fetch(uri)


@pytest.mark.parametrize("fault", ["rollback", "equal-time", "history"])
@pytest.mark.parametrize("method", ["fetch", "fetch_content"])
def test_freshness_preserves_last_accepted_index(fault: str, method: str) -> None:
    """Retain the accepted index when a later response rewrites known history."""
    reader, state = Reader(response(stamp=LATER)), MemoryIndexState()
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")), state
    )
    accepted = getattr(client, method)(URI).index
    data = accepted.document()
    if fault == "rollback":
        data["updated_at"] = STAMP
    if fault == "equal-time":
        data["deprecated"] = {"at": LATER, "by": "github.com/alice", "reason": "Retired"}
    if fault == "history":
        data["updated_at"] = "2026-09-23T00:00:00.000Z"
        data["revisions"][accepted.default_revision_digest]["by"] = "github.com/mallory"
    reader.responses[STORE] = replace(response(), index=encode_index(data, STORE))
    with pytest.raises(InvalidDataError):
        getattr(client, method)(URI)
    assert state.get(STORE, ID) == accepted


@pytest.mark.parametrize("method", ["fetch", "fetch_content"])
def test_known_revocation_blocks_use_but_allows_inspection(method: str) -> None:
    """Allow inspection of revoked bytes while prohibiting their use."""
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader(response(revoked=True)).fetch),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
    )
    result = getattr(client, method)(URI)
    assert result.revoked
    assert result.revision.metadata.id == ID
    with pytest.raises(OperationError, match="revoked"):
        result.for_use()


@pytest.mark.parametrize("method", ["fetch", "fetch_content"])
def test_held_revision_obeys_newer_known_revocation(method: str) -> None:
    """Apply new local revocations to previously fetched objects."""
    reader, state = Reader(response()), MemoryIndexState()
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")), state
    )
    held = getattr(client, method)(URI)
    reader.responses[STORE] = response(stamp=LATER, revoked=True)
    getattr(client, method)(URI)
    assert held.latest_index.updated_at == LATER
    with pytest.raises(OperationError, match="revoked"):
        held.for_use()


def test_held_share_obeys_newer_known_upstream_revocation() -> None:
    """Apply new upstream revocations to held unchanged copies."""
    upstream = StoreUri("csp+https://github.com/bob/store")
    source = CraftUri(upstream, ID, build_revision()[1])
    reader = Reader(response(source=source), response(upstream))
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(StoreUri("csp+https://github.com/bob/store"),),
    )
    held = client.fetch(URI)
    reader.responses[upstream] = response(upstream, stamp=LATER, revoked=True)
    client.fetch(source)
    with pytest.raises(OperationError, match="revoked"):
        held.for_use()


def test_unchanged_upstream_revocation_propagates() -> None:
    """Propagate revocation through a verified unchanged source."""
    upstream = StoreUri("csp+https://github.com/bob/store")
    original = response(upstream, revoked=True)
    source = CraftUri(upstream, ID, original.index.default_revision_digest)
    result = Client(
        BackendStub(
            BackendOperations(fetch=Reader(response(source=source), original).fetch),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
        trusted_stores=(StoreUri("csp+https://github.com/bob/store"),),
    ).fetch(URI)
    assert result.upstream == "revoked"
    assert result.revoked


def test_untrusted_source_never_reaches_backend() -> None:
    """A scheme-wide registration cannot authorize an author-chosen source store."""
    source = CraftUri(StoreUri("csp+https://169.254.169.254/latest"), ID, build_revision()[1])
    reader = Reader(response(source=source))
    requested = []

    def fetch(uri: CraftUri) -> FetchResult:
        requested.append(uri)
        assert uri.store == STORE
        return reader.fetch(uri)

    client = Client(
        BackendStub(BackendOperations(fetch=fetch), UriPrefixAddressing("csp+https://")), MemoryIndexState()
    )
    result = client.fetch(URI)
    assert requested == [URI]
    assert result.upstream == "unknown"
    assert result.upstream_reason == "source store requires user approval"


def test_trusted_stores_can_include_another_backend_family() -> None:
    """A workspace trust list does not require every backend to interpret every scheme."""

    def identity(store: StoreUri) -> StoreUri:
        if store.scheme != "csp+https":
            raise InvalidDataError("store", "unsupported address family")
        return store

    backend = BackendStub(
        BackendOperations(fetch=Reader(response()).fetch), UriPrefixAddressing("csp+https://", store_identity=identity)
    )
    client = Client(backend, MemoryIndexState(), trusted_stores=(StoreUri("csp+file:///srv/team"),))
    assert client.fetch(URI).for_use().metadata.id == ID


def test_trusted_source_chain_stops_after_32_revisions() -> None:
    """An acyclic trusted chain still has a fixed request budget."""
    stores = [StoreUri(f"csp+https://example.com/store/{i}") for i in range(34)]
    digest = build_revision()[1]
    reader = Reader(
        *(response(store, source=CraftUri(stores[i + 1], ID, digest)) for i, store in enumerate(stores[:-1]))
    )
    requested = []

    def fetch(uri: CraftUri) -> FetchResult:
        requested.append(uri)
        return reader.fetch(uri)

    client = Client(
        BackendStub(BackendOperations(fetch=fetch), UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=stores,
    )
    result = client.fetch(CraftUri(stores[0], ID))
    assert len(requested) == 32  # noqa: PLR2004
    assert result.upstream == "unknown"


def test_inaccessible_upstream_is_unknown() -> None:
    """Retain unknown status when source access is denied."""
    source = CraftUri(StoreUri("csp+https://github.com/bob/store"), ID, build_revision()[1])
    result = Client(
        BackendStub(
            BackendOperations(fetch=Reader(response(source=source)).fetch),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
        trusted_stores=(StoreUri("csp+https://github.com/bob/store"),),
    ).fetch(URI)
    assert result.upstream == "unknown"
    assert result.upstream_reason == "PermissionDenied"
    with pytest.warns(UserWarning, match="upstream state could not be verified"):
        assert result.for_use() == result.revision


def test_source_cycle_terminates() -> None:
    """Stop a cyclic source chain without claiming clear upstream state."""
    other = StoreUri("csp+https://github.com/bob/store")
    selected = build_revision()[1]
    reader = Reader(
        response(source=CraftUri(other, ID, selected)), response(other, source=CraftUri(STORE, ID, selected))
    )
    result = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(StoreUri("csp+https://github.com/bob/store"),),
    ).fetch(URI)
    assert result.upstream == "unknown"
    with pytest.warns(UserWarning, match="upstream"):
        assert result.for_use() == result.revision


def test_upstream_integrity_failure_is_unknown() -> None:
    """Warn about corrupt upstream files while allowing verified local bytes."""
    upstream = StoreUri("csp+https://github.com/bob/store")
    original = response(upstream)
    source = CraftUri(upstream, ID, original.index.default_revision_digest)
    corrupted = replace(original, files=RevisionFiles((*original.files.files, File("unexpected", b"x"))))
    result = Client(
        BackendStub(
            BackendOperations(fetch=Reader(response(source=source), corrupted).fetch),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
        trusted_stores=(StoreUri("csp+https://github.com/bob/store"),),
    ).fetch(URI)
    assert result.upstream == "unknown"
    assert result.upstream_reason == "membership_mismatch"
    with pytest.warns(UserWarning, match="upstream"):
        assert result.for_use() == result.revision


class Search:
    """Return a prepared search page and retain the request."""

    def __init__(self, page: SearchResult) -> None:
        self.page = page

    def search(self, request: SearchRequest) -> SearchResult:
        """Capture the request and return the configured page."""
        self.request = request
        return self.page


def test_search_preserves_search_summaries() -> None:
    """Preserve validated search summaries for selective content retrieval."""
    fetched = response()
    item = parse_summary(dump(catalog_entry(str(STORE), fetched.index, verify_revision(*build_revision()))))
    item = search_summary(item)
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader().fetch, search=Search(SearchResult((SearchHit(item),))).search),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
    )
    assert client.search is not None
    result = client.search.search(SearchRequest())
    assert tuple(hit.craft for hit in result.hits) == (item,)


@pytest.mark.parametrize("fault", ["duplicate", "scope", "filter"])
def test_search_rejects_invalid_results(fault: str) -> None:
    """Reject summaries inconsistent with requested filters or page constraints."""
    fetched = response()
    item = parse_summary(dump(catalog_entry(str(STORE), fetched.index, verify_revision(*build_revision()))))
    item = search_summary(item)
    entries = (item, item) if fault == "duplicate" else (item,)
    request = (
        SearchRequest(stores=(StoreUri("csp+https://github.com/other/store"),)) if fault == "scope" else SearchRequest()
    )
    if fault == "filter":
        request = replace(request, author="github.com/other")
    client = Client(
        BackendStub(
            BackendOperations(
                fetch=Reader().fetch, search=Search(SearchResult(tuple(SearchHit(entry) for entry in entries))).search
            ),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
    )
    with pytest.raises(InvalidDataError):
        client.search.search(request)


class Publisher:
    """Capture publication calls and return a prepared mutation result."""

    def __init__(self, result: MutationResult | None) -> None:
        self.result, self.calls = result, 0

    def publish(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        """Record a publish call; a missing fixture must never reach the backend."""
        self.request = (uri, files, "github.com/publisher", source)
        assert self.result is not None
        self.calls += 1
        return self.result

    def update(
        self, uri: CraftUri, files: RevisionFiles, expected_index_digest: str, source: CraftUri | None = None
    ) -> MutationResult:
        """Retain the update precondition before sharing the publication response."""
        self.expected_index_digest = expected_index_digest
        return self.publish(uri, files, source)


def test_publication_checks_input_before_backend() -> None:
    """Reject pinned publication input before invoking the backend."""
    operations = Publisher(None)
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader().fetch, publish=operations.publish, update=operations.update),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
    )
    with pytest.raises(OperationError):
        client.publisher.publish(CraftUri(STORE, ID, build_revision()[1]), build_revision()[0])
    assert operations.calls == 0


def test_mutation_checks_selected_digest_and_advancing_timestamp() -> None:
    """Accept publication, accept an unchanged index that already selects the update, and reject a stale one."""
    fetched = response()
    operations = Publisher(MutationResult(URI, fetched.index.default_revision_digest, fetched.index))
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader().fetch, publish=operations.publish, update=operations.update),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        MemoryIndexState(),
    )
    assert client.publisher.publish(URI, build_revision()[0]).revision == build_revision()[1]
    settled = client.updater.update(URI, build_revision()[0], fetched.index.digest)
    assert settled.index == fetched.index
    files, result = replacement(fetched, None)
    operations.result = replace(result, index=encode_index({**result.index.document(), "updated_at": STAMP}, STORE))
    with pytest.raises(OperationError) as error:
        client.updater.update(URI, files, fetched.index.digest)
    assert (error.value.code, error.value.retryable) == ("TransportError", True)


class LifecycleOperations:
    """Capture lifecycle calls and return a prepared mutation result."""

    def __init__(self, result: MutationResult) -> None:
        self.result = result

    def deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Capture the requested Craft deprecation."""
        self.deprecation_request = (uri, state, expected_index_digest)
        return self.result

    def revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Capture the requested revision revocation."""
        self.revocation_request = (uri, state, expected_index_digest)
        return self.result


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
@pytest.mark.parametrize("fault", ["missing-state", "other-reason", "rollback"])
def test_invalid_lifecycle_result_does_not_poison_memory(operation: str, fault: str) -> None:
    """Reject a lifecycle result that lacks the request or rolls back the reviewed index."""
    previous = response()
    fetched, state = response(stamp=LATER), MemoryIndexState()
    state.accept(STORE, previous.index)
    uri = URI if operation == "deprecate" else CraftUri(STORE, ID, fetched.index.default_revision_digest)
    if fault != "missing-state":
        stamp = "2026-09-20T13:07:00.000Z" if fault == "rollback" else LATER
        document = fetched.index.document()
        document["updated_at"] = stamp
        target = document if operation == "deprecate" else document["revisions"][uri.digest]
        target["deprecated" if operation == "deprecate" else "revoked"] = {
            "at": stamp,
            "by": "github.com/alice",
            "reason": "Other" if fault == "other-reason" else "Retired",
        }
        fetched = replace(fetched, index=encode_index(document, STORE))
    operations = LifecycleOperations(MutationResult(uri, fetched.index.default_revision_digest, fetched.index))
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader().fetch, deprecate=operations.deprecate, revoke=operations.revoke),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
    )
    concern = client.deprecator if operation == "deprecate" else client.revoker
    with pytest.raises(OperationError) as error:
        getattr(concern, operation)(uri, LifecycleChange("Retired"), previous.index.digest)
    assert state.get(STORE, ID) == previous.index
    assert (error.value.code, error.value.retryable) == ("TransportError", True)


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
def test_lifecycle_result_set_by_an_earlier_request_is_accepted(operation: str) -> None:
    """Current state keeps the time of the change that set it, so an identical retry accepts an earlier time."""
    previous = response()
    state = MemoryIndexState()
    state.accept(STORE, previous.index)
    document = response(stamp=LATER).index.document()
    uri = URI if operation == "deprecate" else CraftUri(STORE, ID, previous.index.default_revision_digest)
    target = document if operation == "deprecate" else document["revisions"][uri.digest]
    target["deprecated" if operation == "deprecate" else "revoked"] = {
        "at": STAMP,
        "by": "github.com/alice",
        "reason": "Retired",
    }
    current = encode_index(document, STORE)
    operations = LifecycleOperations(MutationResult(uri, current.default_revision_digest, current))
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader().fetch, deprecate=operations.deprecate, revoke=operations.revoke),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
    )
    concern = client.deprecator if operation == "deprecate" else client.revoker
    result = getattr(concern, operation)(uri, LifecycleChange("Retired"), previous.index.digest)
    assert result.index == current == state.get(STORE, ID)


def test_invalid_revision_does_not_advance_observed_index() -> None:
    """A failed complete fetch retains the last accepted state."""
    state = MemoryIndexState()
    previous = response()
    state.accept(STORE, previous.index)
    newer = response(stamp=LATER)
    corrupted = replace(newer, files=RevisionFiles((*newer.files.files, File("unexpected", b"x"))))
    with pytest.raises(CspError):
        Client(
            BackendStub(
                BackendOperations(fetch=Reader(corrupted).fetch), addressing=UriPrefixAddressing("csp+https://")
            ),
            state,
        ).fetch(URI)
    assert state.get(STORE, ID) == previous.index


def test_deprecation_result_preserves_requested_type() -> None:
    """Accept a matching Craft deprecation and forward its conditional write."""
    fetched = response(stamp=LATER)
    deprecation = Deprecation(LATER, UserUri("github.com/alice"), "Retired")
    data = fetched.index.document()
    data["deprecated"] = deprecation.document()
    index = encode_index(data, STORE)
    operations = LifecycleOperations(MutationResult(URI, index.default_revision_digest, index))
    state = MemoryIndexState()
    previous = response()
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader(previous).fetch, deprecate=operations.deprecate, revoke=operations.revoke),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
    )
    assert client.deprecator is not None
    request = LifecycleChange(deprecation.reason)
    result = client.deprecator.deprecate(URI, request, previous.index.digest)
    assert result.index.deprecated == deprecation
    assert operations.deprecation_request == (URI, request, previous.index.digest)
    assert state.get(STORE, ID) == result.index


def test_revocation_result_preserves_requested_type() -> None:
    """Accept a matching pinned revision revocation and forward its conditional write."""
    fetched = response(stamp=LATER)
    revocation = Revocation(LATER, UserUri("github.com/alice"), "Unsafe")
    data = fetched.index.document()
    data["revisions"][fetched.index.default_revision_digest]["revoked"] = revocation.document()
    index = encode_index(data, STORE)
    pinned = CraftUri(STORE, ID, index.default_revision_digest)
    operations = LifecycleOperations(MutationResult(pinned, index.default_revision_digest, index))
    state = MemoryIndexState()
    previous = response()
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader(previous).fetch, deprecate=operations.deprecate, revoke=operations.revoke),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
    )
    assert client.revoker is not None
    request = LifecycleChange(revocation.reason)
    result = client.revoker.revoke(pinned, request, previous.index.digest)
    assert result.index.revisions[index.default_revision_digest].revoked == revocation
    assert operations.revocation_request == (pinned, request, previous.index.digest)
    assert state.get(STORE, ID) == result.index
