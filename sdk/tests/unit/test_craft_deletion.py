"""Craft deletion: tombstones, consumer markers, client acknowledgements, RPC, and the backend contract."""

from dataclasses import replace
from pathlib import Path

import pytest
from helpers import ID, LATER, STAMP, STORE, URI, BackendStub, response, store_metadata

from csp_sdk.backend import (
    BackendOperations,
    DeleteResult,
    DeletionChange,
    FetchResult,
    ResolveResult,
    UriPrefixAddressing,
)
from csp_sdk.client import Client
from csp_sdk.client.state import FileIndexState, MemoryIndexState
from csp_sdk.errors import (
    DeletedError,
    InvalidParameterError,
    NotFoundError,
    PreconditionFailedError,
    Resource,
    ResourceKind,
    TransportError,
)
from csp_sdk.model import CraftUri, Deletion, StoreUri
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.index import (
    check_tombstone_successor,
    encode_tombstone,
    parse_stored,
    parse_stored_index,
    parse_tombstone,
)
from csp_sdk.model.publication import delete_craft
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.wire import ERROR_NAMES, decode_deletion
from csp_sdk.testing import check_delete, check_mutation_rejections

ACTOR = "github.com/alice"
ADDRESSING = UriPrefixAddressing("csp+https://")


def tombstone(stamp: str = LATER, **deleted: str) -> dict:
    """Build a valid tombstone document with optional deletion fields."""
    return {
        "csp_spec": "0.19.0",
        "id": ID,
        "updated_at": stamp,
        "deleted": {"at": stamp, "by": ACTOR, **deleted},
    }


class _MemoryStore:
    """A disposable store that deletes by replacing its index with a tombstone."""

    def __init__(self, fault: str = "") -> None:
        self.current = response()
        self.deleted = None
        self.fault = fault

    @property
    def backend(self) -> BackendStub:
        """Bind the fixture operations for portable contract checks."""
        return BackendStub(
            BackendOperations(fetch=self.fetch, resolve=self.resolve, delete=self.delete), addressing=ADDRESSING
        )

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Return fixed store metadata."""
        return ResolveResult(store_metadata(store))

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Fail with Deleted after deletion, as a conforming store does."""
        if uri.id != ID:
            raise NotFoundError("absent", resource=Resource(kind=ResourceKind.CRAFT))
        if self.deleted is not None:
            raise DeletedError("deleted", resource=Resource(kind=ResourceKind.CRAFT))
        if uri.digest is not None and uri.digest not in self.current.index.revisions:
            raise NotFoundError("unlisted")
        return replace(self.current, uri=uri)

    def delete(self, uri: CraftUri, deletion: DeletionChange, expected: str) -> DeleteResult:
        """Replace the index with a tombstone, optionally under an injected fault, or answer with the tombstone."""
        if uri.digest is not None:
            raise InvalidParameterError("unpinned CraftUri required")
        if self.deleted is not None and uri.id == ID:
            return DeleteResult(uri, self.deleted)
        index = self.fetch(uri).index
        if expected != index.digest:
            raise PreconditionFailedError("stale")
        by = "github.com/mallory" if self.fault == "actor" else ACTOR
        self.deleted = delete_craft(index, Deletion(LATER, by, deletion.reason))
        return DeleteResult(uri, self.deleted)


def test_tombstone_round_trip_and_storage_read() -> None:
    """Parse a tombstone and surface it as Deleted when read as an index."""
    record = encode_tombstone(tombstone(reason="Leaked a token."))
    assert record.deleted == Deletion(LATER, ACTOR, "Leaked a token.")
    assert parse_stored(record.raw, STORE, ID) == record
    with pytest.raises(DeletedError):
        parse_stored_index(record.raw, STORE, ID)
    assert parse_stored_index(response().index.raw, STORE, ID) == response().index


@pytest.mark.parametrize(
    "document",
    [
        {**tombstone(), "name": "retry-helper"},
        {**tombstone(), "revisions": {}},
        {**tombstone(), "updated_at": STAMP},
        {**tombstone(), "id": "craft_00000000008008000000000000"},
    ],
)
def test_tombstone_rejects_retained_content_and_mismatches(document: dict) -> None:
    """Reject tombstones that keep content, disagree on time, or name another Craft."""
    with pytest.raises(InvalidDataError):
        parse_tombstone(dump(document), ID)


def test_tombstone_successor_rules() -> None:
    """Accept a later tombstone once and reject rewrites or earlier deletion times."""
    index = response().index
    record = delete_craft(index, Deletion(LATER, ACTOR))
    check_tombstone_successor(index, record)
    check_tombstone_successor(record, record)
    with pytest.raises(InvalidDataError):
        delete_craft(index, Deletion(STAMP, ACTOR))
    with pytest.raises(InvalidDataError):
        check_tombstone_successor(record, encode_tombstone(tombstone(reason="Rewritten.")))


@pytest.mark.parametrize("state", [MemoryIndexState, FileIndexState])
def test_deletion_marker_rejects_later_indices(state: type, tmp_path: Path) -> None:
    """Remember deletion and refuse any later index from the same store."""
    storage = state(tmp_path) if state is FileIndexState else state()
    storage.accept(STORE, response().index)
    storage.mark_deleted(STORE, ID)
    assert storage.is_deleted(STORE, ID)
    assert storage.get(STORE, ID) is None
    with pytest.raises(InvalidDataError, match="after deleting"):
        storage.accept(STORE, response(stamp=LATER).index)
    if state is FileIndexState:
        assert FileIndexState(tmp_path).is_deleted(STORE, ID)


def test_client_delete_records_deletion_and_refuses_use() -> None:
    """Record a verified deletion and refuse further use of held content."""
    store = _MemoryStore()
    client = Client(store.backend, MemoryIndexState())
    fetched = client.fetch(URI)
    assert client.deleter is not None
    result = client.deleter.delete(URI, DeletionChange("Wrong store."), fetched.index.digest)
    assert result.index.deleted.reason == "Wrong store."
    assert fetched.deleted
    with pytest.raises(DeletedError):
        fetched.for_use()
    with pytest.raises(DeletedError):
        client.fetch(URI)


def test_client_marks_deletion_reported_by_fetch() -> None:
    """Treat a Deleted fetch as terminal for held revisions."""
    store = _MemoryStore()
    state = MemoryIndexState()
    client = Client(store.backend, state)
    fetched = client.fetch(URI)
    store.deleted = delete_craft(fetched.index, Deletion(LATER, ACTOR))
    with pytest.raises(DeletedError):
        client.fetch(URI)
    assert state.is_deleted(STORE, ID)
    with pytest.raises(DeletedError):
        fetched.for_use()


def test_client_accepts_a_tombstone_recorded_by_another_request() -> None:
    """The intended result holds once the Craft is deleted, whoever recorded the tombstone."""
    store = _MemoryStore(fault="actor")
    client = Client(store.backend, MemoryIndexState())
    index = client.fetch(URI).index
    assert client.deleter is not None
    assert client.deleter.delete(URI, DeletionChange(), index.digest).index.deleted.by == "github.com/mallory"


@pytest.mark.parametrize("fresh", [False, True])
def test_client_accepts_an_identical_retry_of_a_committed_deletion(*, fresh: bool) -> None:
    """A resent deletion succeeds with the tombstone, from the stale digest and from an empty client state."""
    store = _MemoryStore()
    client = Client(store.backend, MemoryIndexState())
    before = client.fetch(URI).index
    assert client.deleter is not None
    deletion = DeletionChange("Wrong store.")
    committed = client.deleter.delete(URI, deletion, before.digest)
    state = MemoryIndexState()
    retrying = Client(store.backend, state) if fresh else client
    assert retrying.deleter is not None
    retried = retrying.deleter.delete(URI, deletion, before.digest)
    assert retried.index == committed.index == store.deleted
    if fresh:
        assert state.is_deleted(STORE, ID)


@pytest.mark.parametrize("fault", ["identity", "rollback"])
def test_client_rejects_a_tombstone_that_does_not_hold(fault: str) -> None:
    """A tombstone for another Craft or one that precedes the reviewed index is a retryable transport failure."""
    store = _MemoryStore()
    reviewed = store.current.index
    other = "craft_00000000008008000000000000"
    record = encode_tombstone(
        {**tombstone(), "id": other} if fault == "identity" else tombstone(stamp="2026-09-02T00:00:00.000Z")
    )
    retire = []
    operations = replace(store.backend.operations, delete=lambda uri, _deletion, _expected: DeleteResult(uri, record))
    client = Client(
        BackendStub(operations, addressing=ADDRESSING), MemoryIndexState(), invalid_ack=lambda: retire.append(1)
    )
    client.fetch(URI)
    assert client.deleter is not None
    with pytest.raises(TransportError) as error:
        client.deleter.delete(URI, DeletionChange(), reviewed.digest)
    assert error.value.retryable
    assert retire == [1]


def test_client_requires_unpinned_uri() -> None:
    """Reject a pinned CraftUri before writing."""
    client = Client(_MemoryStore().backend, MemoryIndexState())
    assert client.deleter is not None
    with pytest.raises(InvalidParameterError):
        client.deleter.delete(CraftUri(STORE, ID, response().index.default_revision_digest), DeletionChange(), "x")


def test_rpc_delete_round_trip_and_deleted_error() -> None:
    """Advertise, serve and decode crafts/delete, then report Deleted on fetch."""
    store = _MemoryStore()
    dispatcher = Dispatcher(store.backend)
    assert any(method["name"] == "crafts/delete" for method in dispatcher.discover()["methods"])
    value = dispatcher.call(
        "crafts/delete",
        {
            "craft_uri": str(URI),
            "reason": "Wrong store.",
            "expected_index_digest": store.current.index.digest,
        },
    )
    assert value == {"craft": {"tombstone": store.deleted.document()}}
    assert value["craft"]["tombstone"]["deleted"]["reason"] == "Wrong store."
    assert decode_deletion(value, URI).index == store.deleted
    with pytest.raises(RpcError) as error:
        dispatcher.call("crafts/fetch", {"craft_uri": str(URI)})
    assert ERROR_NAMES[error.value.code] == "Deleted"


@pytest.mark.parametrize(
    "value",
    [
        {"tombstone": tombstone()},
        {"craft": {"tombstone": {k: v for k, v in tombstone().items() if k != "csp_spec"}}},
        {"craft": {"tombstone": {k: v for k, v in tombstone().items() if k != "deleted"}}},
        {"craft": {"index": tombstone()}},
        {"craft": {"tombstone": tombstone(), "unexpected": True}},
    ],
)
def test_decode_deletion_rejects_invalid_acknowledgements(value: dict) -> None:
    """Reject acknowledgements with an invalid result shape or index."""
    with pytest.raises(InvalidDataError):
        decode_deletion(value, URI)


def test_delete_contract_passes_for_conforming_backend() -> None:
    """Pass the portable deletion contract for a conforming store."""
    store = _MemoryStore()
    result = check_delete(store.backend, store.backend, URI, store.current.files, DeletionChange("Wrong store."))
    assert result.index.id == ID


def test_delete_contract_catches_actor_fault() -> None:
    """Catch a store that records another deletion actor."""
    store = _MemoryStore(fault="actor")
    with pytest.raises(InvalidDataError, match="requested deletion"):
        check_delete(store.backend, store.backend, URI, store.current.files, DeletionChange(), actor=ACTOR)


def test_mutation_rejections_cover_delete() -> None:
    """Reject invalid deletions without deleting the fixture Craft."""
    store = _MemoryStore()
    absent = CraftUri(STORE, "craft_00000000008008000000000000")
    check_mutation_rejections(
        store.backend, store.backend, URI, store.current.files, ACTOR, absent=(absent, store.current.files)
    )
    assert store.deleted is None
