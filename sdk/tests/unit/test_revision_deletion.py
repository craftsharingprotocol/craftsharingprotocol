"""Revision deletion: index records, client acknowledgements, RPC, and the backend contract."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from helpers import ID, LATER, STAMP, STORE, URI, BackendStub, build_revision, store_metadata

from csp_sdk.backend import (
    BackendOperations,
    DeletionChange,
    FetchResult,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    ResolveResult,
    RevisionDeleteResult,
    UriPrefixAddressing,
)
from csp_sdk.client import Client
from csp_sdk.client.state import MemoryIndexState
from csp_sdk.errors import (
    DeletedError,
    InvalidParameterError,
    NotFoundError,
    PreconditionFailedError,
    Resource,
    ResourceKind,
    TransportError,
)
from csp_sdk.model import CraftIndex, CraftUri, Deletion, File, RevisionFiles, StoreUri
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.index import check_index_successor, encode_index
from csp_sdk.model.publication import delete_revision, index_timestamp, prepare_revision, reject_deleted_revision
from csp_sdk.model.revision import digest as manifest_digest
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.errors import INVALID_PARAMS
from csp_sdk.rpc.wire import ERROR_NAMES, decode_revision_deletion
from csp_sdk.testing import check_delete_revision, check_mutation_rejections
from csp_sdk.toolbox.publication import (
    lifecycle_settled,
    plan_lifecycle,
    plan_revision_deletion,
    publication_settled,
    revision_deletion_settled,
)

ACTOR = "github.com/alice"
ADDRESSING = UriPrefixAddressing("csp+https://")
OLD_FILES, OLD = build_revision(extra=[File("references/notes.md", b"Earlier notes.\n")])
NEW_FILES, NEW = build_revision()
SOURCE = CraftUri(StoreUri("csp+https://github.com/bob/store"), ID, OLD)


def index_document(**old: object) -> dict:
    """Build a two-revision index whose older revision carries optional extra fields."""
    return {
        "csp_spec": "0.19.0",
        "id": ID,
        "default_revision_digest": NEW,
        "updated_at": STAMP,
        "revisions": {
            OLD: {"published_at": "2026-09-01T00:00:00.000Z", "by": ACTOR, **old},
            NEW: {"published_at": STAMP, "by": ACTOR},
        },
    }


def two_revisions(**old: object) -> CraftIndex:
    """Return a valid index with a deletable older revision."""
    return encode_index(index_document(**old), STORE)


class _MemoryStore:
    """A disposable two-revision store that deletes one revision's files."""

    def __init__(self, fault: str = "") -> None:
        self.index = two_revisions()
        self.files = {OLD: OLD_FILES, NEW: NEW_FILES}
        self.fault = fault

    @property
    def backend(self) -> BackendStub:
        """Bind the fixture operations for portable contract checks."""
        operations = BackendOperations(
            fetch=self.fetch,
            resolve=self.resolve,
            update=self.update,
            revoke=self.revoke,
            delete_revision=self.delete_revision,
        )
        return BackendStub(operations, addressing=ADDRESSING)

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Return fixed store metadata."""
        return ResolveResult(store_metadata(store))

    def _lookup(self, uri: CraftUri) -> CraftIndex:
        if uri.id != ID:
            raise NotFoundError("absent", resource=Resource(kind=ResourceKind.CRAFT))
        if uri.digest is not None and uri.digest not in self.index.revisions:
            raise NotFoundError("unlisted", resource=Resource(kind=ResourceKind.REVISION))
        return self.index

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Fail with Deleted for a deleted pinned revision, as a conforming store does."""
        index = self._lookup(uri)
        selected = uri.digest or index.default_revision_digest
        reject_deleted_revision(index, selected)
        return FetchResult(uri, index, self.files[selected])

    def update(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        """Answer a settled update, reject reselection of a deleted digest, and otherwise refuse."""
        if uri.digest is not None:
            raise InvalidParameterError("unpinned CraftUri required")
        index = self._lookup(uri)
        if publication_settled(index, prepare_revision(files, uri.id), ACTOR, source, expected=expected):
            return MutationResult(uri, index.default_revision_digest, index)
        if expected != index.digest:
            raise PreconditionFailedError("stale")
        reject_deleted_revision(index, manifest_digest(files.get("craft_manifest.json").content))
        raise InvalidParameterError("fixture update only rejects")

    def revoke(self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected: str) -> MutationResult:
        """Apply the toolbox lifecycle plan, which rejects deleted revisions."""
        index = self._lookup(uri)
        if uri.digest is None:
            raise InvalidParameterError("pinned CraftUri required")
        if lifecycle_settled(uri, index, state, actor=ACTOR):
            return MutationResult(uri, uri.digest, index)
        if expected != index.digest:
            raise PreconditionFailedError("stale")
        self.index, selected = plan_lifecycle(
            uri, index, state, index_timestamp(datetime.now(UTC), index.updated_at), actor=ACTOR
        )
        return MutationResult(uri, selected, self.index)

    def delete_revision(self, uri: CraftUri, deletion: DeletionChange, expected: str) -> RevisionDeleteResult:
        """Apply the toolbox deletion plan, optionally under an injected fault."""
        if uri.digest is None:
            raise InvalidParameterError("pinned CraftUri required")
        index = self._lookup(uri)
        if revision_deletion_settled(uri, index):
            return RevisionDeleteResult(uri, index)
        if expected != index.digest:
            raise PreconditionFailedError("stale")
        change = DeletionChange(deletion.reason) if self.fault == "actor" else deletion
        stamp = index_timestamp(datetime.now(UTC), index.updated_at)
        self.index = plan_revision_deletion(
            uri, index, change, stamp, actor="github.com/mallory" if self.fault == "actor" else ACTOR
        )
        del self.files[uri.digest]
        return RevisionDeleteResult(uri, self.index)


def test_delete_revision_keeps_record_and_drops_revocation() -> None:
    """Keep the publication record and source, drop the revocation, and leave other revisions intact."""
    revoked = {"at": STAMP, "by": ACTOR, "reason": "Leaked a token."}
    index = two_revisions(source=str(SOURCE), revoked=revoked)
    deleted = delete_revision(index, CraftUri(STORE, ID, OLD), Deletion(LATER, ACTOR, "Leaked a token."))
    record = deleted.revisions[OLD]
    assert record.deleted == Deletion(LATER, ACTOR, "Leaked a token.")
    assert record.revoked is None
    assert record.source == SOURCE
    assert deleted.revisions[NEW] == index.revisions[NEW]
    assert deleted.updated_at == LATER
    check_index_successor(index, deleted)


def test_delete_revision_rejects_default_and_repeats() -> None:
    """Refuse the default revision and a second deletion of the same digest."""
    index = two_revisions()
    with pytest.raises(InvalidDataError, match="default revision"):
        delete_revision(index, CraftUri(STORE, ID, NEW), Deletion(LATER, ACTOR))
    deleted = delete_revision(index, CraftUri(STORE, ID, OLD), Deletion(LATER, ACTOR))
    with pytest.raises(DeletedError):
        delete_revision(deleted, CraftUri(STORE, ID, OLD), Deletion("2026-09-23T00:00:00.000Z", ACTOR))


def test_plan_revision_deletion_reports_reasons() -> None:
    """Map default, unpinned and unlisted deletions to their portable errors."""
    index = two_revisions()
    change = DeletionChange()
    with pytest.raises(InvalidParameterError) as default:
        plan_revision_deletion(CraftUri(STORE, ID, NEW), index, change, LATER, actor=ACTOR)
    assert default.value.reason == "default_revision_deletion"
    with pytest.raises(InvalidParameterError) as unpinned:
        plan_revision_deletion(URI, index, change, LATER, actor=ACTOR)
    assert unpinned.value.reason == "craft_uri_revision_required"
    with pytest.raises(NotFoundError):
        plan_revision_deletion(CraftUri(STORE, ID, "sha256:" + "0" * 64), index, change, LATER, actor=ACTOR)


@pytest.mark.parametrize(
    "document",
    [
        index_document(
            deleted={"at": STAMP, "by": ACTOR}, revoked={"at": STAMP, "by": ACTOR, "reason": "Leaked a token."}
        ),
        {**index_document(deleted={"at": STAMP, "by": ACTOR}), "default_revision_digest": OLD},
    ],
)
def test_index_rejects_revoked_or_default_deleted_revision(document: dict) -> None:
    """Reject a deleted record that is still revoked or still selected."""
    with pytest.raises(InvalidDataError):
        encode_index(document, STORE)


def test_successor_rejects_restored_revision() -> None:
    """Treat a later index that clears a deletion as rewritten history."""
    deleted = two_revisions(deleted={"at": STAMP, "by": ACTOR})
    restored = encode_index({**index_document(), "updated_at": LATER}, STORE)
    with pytest.raises(InvalidDataError, match="deleted revision"):
        check_index_successor(deleted, restored)


def test_revoking_deleted_revision_fails_with_deleted() -> None:
    """Refuse lifecycle changes to a deleted revision."""
    deleted = two_revisions(deleted={"at": STAMP, "by": ACTOR})
    with pytest.raises(DeletedError):
        plan_lifecycle(CraftUri(STORE, ID, OLD), deleted, LifecycleChange("Unsafe"), LATER, actor=ACTOR)


def test_client_delete_revision_disables_only_that_revision() -> None:
    """Accept the deletion, disable the held revision, and keep the Craft usable."""
    store = _MemoryStore()
    client = Client(store.backend, MemoryIndexState())
    old = client.fetch(CraftUri(STORE, ID, OLD))
    assert client.revision_deleter is not None
    result = client.revision_deleter.delete_revision(
        CraftUri(STORE, ID, OLD), DeletionChange("Leaked a token."), old.index.digest
    )
    assert result.index.revisions[OLD].deleted is not None
    assert old.deleted
    with pytest.raises(DeletedError):
        old.for_use()
    with pytest.raises(DeletedError):
        client.fetch(CraftUri(STORE, ID, OLD))
    current = client.fetch(URI)
    assert not current.deleted
    assert current.for_use().digest == NEW


def test_client_accepts_a_deletion_recorded_by_another_request() -> None:
    """The intended result holds when the revision is deleted, whoever recorded the deletion."""
    store = _MemoryStore(fault="actor")
    client = Client(store.backend, MemoryIndexState())
    index = client.fetch(URI).index
    assert client.revision_deleter is not None
    result = client.revision_deleter.delete_revision(CraftUri(STORE, ID, OLD), DeletionChange(), index.digest)
    assert result.index.revisions[OLD].deleted.by == "github.com/mallory"


@pytest.mark.parametrize("fresh", [False, True])
def test_client_accepts_an_identical_retry_of_a_committed_revision_deletion(*, fresh: bool) -> None:
    """A resent deletion succeeds with the current index, from the stale digest and from an empty client state."""
    store = _MemoryStore()
    pinned = CraftUri(STORE, ID, OLD)
    client = Client(store.backend, MemoryIndexState())
    before = client.fetch(URI).index
    assert client.revision_deleter is not None
    deletion = DeletionChange("Leaked a token.")
    committed = client.revision_deleter.delete_revision(pinned, deletion, before.digest)
    retrying = Client(store.backend, MemoryIndexState()) if fresh else client
    assert retrying.revision_deleter is not None
    retried = retrying.revision_deleter.delete_revision(pinned, deletion, before.digest)
    assert retried.index == committed.index == store.index
    with pytest.raises(DeletedError):
        retrying.fetch(pinned)


@pytest.mark.parametrize("fault", ["not-deleted", "rollback"])
def test_client_rejects_a_revision_deletion_ack_that_does_not_hold(fault: str) -> None:
    """An index that keeps the revision or rolls back the reviewed state is a retryable transport failure."""
    store = _MemoryStore()
    client = Client(store.backend, MemoryIndexState())
    reviewed = client.fetch(URI).index
    earlier = "2026-09-02T00:00:00.000Z"
    answer = (
        reviewed
        if fault == "not-deleted"
        else encode_index({**index_document(deleted={"at": earlier, "by": ACTOR}), "updated_at": earlier}, STORE)
    )
    retire = []
    operations = replace(
        store.backend.operations,
        delete_revision=lambda uri, _deletion, _expected: RevisionDeleteResult(uri, answer),
    )
    client = Client(
        BackendStub(operations, addressing=ADDRESSING), MemoryIndexState(), invalid_ack=lambda: retire.append(1)
    )
    client.fetch(URI)
    assert client.revision_deleter is not None
    with pytest.raises(TransportError) as error:
        client.revision_deleter.delete_revision(CraftUri(STORE, ID, OLD), DeletionChange(), reviewed.digest)
    assert error.value.retryable
    assert retire == [1]


def test_client_requires_pinned_uri() -> None:
    """Reject an unpinned CraftUri before writing."""
    client = Client(_MemoryStore().backend, MemoryIndexState())
    assert client.revision_deleter is not None
    with pytest.raises(InvalidParameterError):
        client.revision_deleter.delete_revision(URI, DeletionChange(), "x")


def test_rpc_revision_delete_round_trip_and_deleted_error() -> None:
    """Advertise, serve and decode crafts/revisions/delete, then report Deleted on a pinned fetch."""
    store = _MemoryStore()
    dispatcher = Dispatcher(store.backend)
    assert any(method["name"] == "crafts/revisions/delete" for method in dispatcher.discover()["methods"])
    pinned = CraftUri(STORE, ID, OLD)
    value = dispatcher.call(
        "crafts/revisions/delete",
        {
            "craft_uri": str(pinned),
            "reason": "Leaked a token.",
            "expected_index_digest": store.index.digest,
        },
    )
    assert value == {"craft": {"index": store.index.document(), "index_digest": store.index.digest}}
    assert decode_revision_deletion(value, pinned).index == store.index
    with pytest.raises(RpcError) as error:
        dispatcher.call("crafts/fetch", {"craft_uri": str(pinned)})
    assert ERROR_NAMES[error.value.code] == "Deleted"
    with pytest.raises(RpcError) as default:
        dispatcher.call(
            "crafts/revisions/delete",
            {
                "craft_uri": str(CraftUri(STORE, ID, NEW)),
                "expected_index_digest": store.index.digest,
            },
        )
    assert default.value.code == INVALID_PARAMS
    assert default.value.data["reason"] == "default_revision_deletion"


def test_decode_revision_deletion_rejects_index_without_deletion() -> None:
    """Reject an acknowledgement whose index does not delete the requested revision."""
    index = two_revisions()
    value = {"craft": {"index": index.document(), "index_digest": index.digest}}
    with pytest.raises(InvalidDataError, match="does not delete the requested revision"):
        decode_revision_deletion(value, CraftUri(STORE, ID, OLD))


def test_delete_revision_contract_passes_for_conforming_backend() -> None:
    """Pass the portable revision deletion contract for a conforming store."""
    store = _MemoryStore()
    result = check_delete_revision(
        store.backend, store.backend, CraftUri(STORE, ID, OLD), OLD_FILES, DeletionChange("Leaked a token.")
    )
    assert result.index.revisions[OLD].deleted is not None


def test_delete_revision_contract_catches_actor_fault() -> None:
    """Catch a store that records another deletion actor."""
    store = _MemoryStore(fault="actor")
    with pytest.raises(InvalidDataError, match="deletion differs"):
        check_delete_revision(
            store.backend, store.backend, CraftUri(STORE, ID, OLD), OLD_FILES, DeletionChange(), actor=ACTOR
        )


def test_mutation_rejections_cover_revision_delete() -> None:
    """Reject invalid revision deletions without deleting any revision."""
    store = _MemoryStore()
    absent = CraftUri(STORE, "craft_00000000008008000000000000")
    files = replace(NEW_FILES)
    check_mutation_rejections(store.backend, store.backend, URI, files, ACTOR, absent=(absent, files))
    assert all(record.deleted is None for record in store.index.revisions.values())
