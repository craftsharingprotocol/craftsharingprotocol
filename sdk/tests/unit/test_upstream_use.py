"""Use-time lifecycle decisions with unavailable source stores."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import ID, LATER, STORE, URI, BackendStub, build_revision, response, valid_metadata
from test_client import Reader
from test_publication_ack import replacement

from csp_sdk.backend import BackendOperations, FetchResult, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.client.state import FileIndexState
from csp_sdk.errors import DeletedError, OperationError, Resource, ResourceKind, UnavailableError
from csp_sdk.errors import UnsupportedSpecVersionError as UnsupportedStoredVersionError
from csp_sdk.model import encode_index
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri

UPSTREAM = StoreUri("csp+https://github.com/bob/store")
SOURCE = CraftUri(UPSTREAM, ID, build_revision()[1])


@pytest.mark.parametrize("resolution", ["compatible", "revoked", "deleted"])
def test_incompatible_lifecycle_suspends_held_and_unchanged_revisions(tmp_path: Path, resolution: str) -> None:
    """Persist a confirmed incompatibility through offline reads until current lifecycle can be verified."""
    reader = Reader(response(source=SOURCE), response(UPSTREAM))
    failure: OperationError | None = None

    def fetch(uri: CraftUri) -> FetchResult:
        if uri.store == UPSTREAM and failure is not None:
            raise failure
        return reader.fetch(uri)

    backend = BackendStub(BackendOperations(fetch=fetch), addressing=UriPrefixAddressing("csp+https://"))
    state = FileIndexState(tmp_path)
    client = Client(backend, state, trusted_stores=(UPSTREAM,))
    primary = client.fetch(SOURCE)
    share = client.fetch(URI)
    accepted = state.get(UPSTREAM, ID)

    failure = UnsupportedStoredVersionError("requires version 0.2", resource=Resource(kind=ResourceKind.CRAFT_INDEX))
    with pytest.raises(UnsupportedStoredVersionError):
        client.fetch(SOURCE)
    assert state.get(UPSTREAM, ID) == accepted
    for item in (primary, share, client.fetch(URI)):
        with pytest.raises(UnsupportedStoredVersionError, match="upgrade required"):
            item.for_use()

    failure = UnavailableError("offline")
    restarted = Client(backend, FileIndexState(tmp_path), trusted_stores=(UPSTREAM,))
    with pytest.raises(UnsupportedStoredVersionError, match="upgrade required"):
        restarted.fetch(URI).for_use()

    failure = None
    reader.responses[UPSTREAM] = response(UPSTREAM, stamp=LATER, revoked=resolution == "revoked")
    if resolution == "deleted":
        failure = DeletedError("deleted pin", resource=Resource(kind=ResourceKind.REVISION))
    recovered = restarted.fetch(URI)
    for item in (primary, share, recovered):
        if resolution == "compatible":
            assert item.for_use().digest == SOURCE.digest
        else:
            with pytest.raises(OperationError) as error:
                item.for_use()
            assert error.value.code == resolution.title()


def test_incompatible_first_source_claim_does_not_suspend_downstream() -> None:
    """Only a previously verified source can propagate a version hold."""
    reader = Reader(response(source=SOURCE))

    def fetch(uri: CraftUri) -> FetchResult:
        if uri.store == UPSTREAM:
            raise UnsupportedStoredVersionError("requires version 0.2")
        return reader.fetch(uri)

    item = Client(
        BackendStub(BackendOperations(fetch=fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(UPSTREAM,),
    ).fetch(URI)
    assert item.upstream_reason == "UnsupportedSpecVersion"
    with pytest.warns(UserWarning, match="upstream"):
        assert item.for_use().digest == SOURCE.digest


def test_incompatible_revision_does_not_suspend_another_pin() -> None:
    """A successful check of another pin leaves the affected revision suspended."""
    original = response()
    updated_files, update = replacement(original, None)
    first = replace(URI, digest=original.index.default_revision_digest)
    second = replace(URI, digest=update.index.default_revision_digest)
    incompatible = False

    def fetch(uri: CraftUri) -> FetchResult:
        if uri == first and incompatible:
            raise UnsupportedStoredVersionError(
                "requires version 0.2", resource=Resource(kind=ResourceKind.CRAFT_MANIFEST)
            )
        return FetchResult(uri, update.index, original.files if uri == first else updated_files)

    client = Client(
        BackendStub(BackendOperations(fetch=fetch), addressing=UriPrefixAddressing("csp+https://")), MemoryIndexState()
    )
    held = client.fetch(first)
    incompatible = True
    with pytest.raises(UnsupportedStoredVersionError):
        client.fetch(first)
    assert client.fetch(second).for_use().digest == second.digest
    with pytest.raises(UnsupportedStoredVersionError, match="upgrade required"):
        held.for_use()


def test_compatible_fetch_cannot_clear_a_concurrent_version_observation(tmp_path: Path) -> None:
    """A read started before a second consumer sees an incompatibility cannot clear the hold."""
    addressing = UriPrefixAddressing("csp+https://")
    reader = Reader(response(stamp=LATER))

    def incompatible(_uri: CraftUri) -> FetchResult:
        raise UnsupportedStoredVersionError("requires version 0.2")

    other = Client(BackendStub(BackendOperations(fetch=incompatible), addressing=addressing), FileIndexState(tmp_path))

    def overlaps_error(uri: CraftUri) -> FetchResult:
        result = reader.fetch(uri)
        with pytest.raises(UnsupportedStoredVersionError):
            other.fetch(uri)
        return result

    state = FileIndexState(tmp_path)
    normal = Client(BackendStub(BackendOperations(fetch=reader.fetch), addressing=addressing), state)
    held = normal.fetch(URI)
    overlapping = Client(BackendStub(BackendOperations(fetch=overlaps_error), addressing=addressing), state).fetch(URI)
    for item in (held, overlapping):
        with pytest.raises(UnsupportedStoredVersionError, match="upgrade required"):
            item.for_use()

    compatible = reader.responses[STORE]
    reader.responses[STORE] = response()
    with pytest.raises(InvalidDataError, match="rolled back"):
        normal.fetch(URI)
    with pytest.raises(UnsupportedStoredVersionError, match="upgrade required"):
        held.for_use()

    reader.responses[STORE] = compatible
    assert normal.fetch(URI).for_use().digest == held.for_use().digest


@pytest.mark.parametrize("failure", ["offline", "rollback", "invalid"])
@pytest.mark.parametrize("transitive", [False, True])
def test_known_upstream_revocation_survives_refetch(failure: str, *, transitive: bool) -> None:
    """Retain accepted revocations through direct and transitive source outages."""
    origin = StoreUri("csp+https://github.com/origin/store") if transitive else UPSTREAM
    reader = Reader(response(source=SOURCE), response(origin, stamp=LATER, revoked=True))
    if transitive:
        reader.responses[UPSTREAM] = response(UPSTREAM, source=CraftUri(origin, ID, SOURCE.digest))
    state = MemoryIndexState()
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        state,
        trusted_stores=(UPSTREAM, StoreUri("csp+https://github.com/origin/store")),
    )
    held = client.fetch(URI)
    assert held.revoked
    accepted = state.get(origin, ID)
    if failure == "offline":
        del reader.responses[origin]
    elif failure == "rollback":
        reader.responses[origin] = response(origin)
    else:
        item = response(origin)
        reader.responses[origin] = replace(item, index=replace(item.index, raw=b"private invalid diagnostic"))
    restarted = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        state,
        trusted_stores=(UPSTREAM, StoreUri("csp+https://github.com/origin/store")),
    )
    refetched = restarted.fetch(URI)
    assert refetched.upstream == "unknown"
    assert state.get(origin, ID) == accepted
    for item in (held, refetched):
        with pytest.raises(OperationError) as error:
            item.for_use()
        assert error.value.code == "Revoked"


def test_newer_cleared_revocation_restores_held_and_refetched_copies() -> None:
    """A verified newer clear replaces a cached revocation without accepting rollback."""
    reader = Reader(response(source=SOURCE), response(UPSTREAM, revoked=True))
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(UPSTREAM,),
    )
    held = client.fetch(URI)
    reader.responses[UPSTREAM] = response(UPSTREAM, stamp=LATER)
    client.fetch(SOURCE)
    assert held.for_use() == held.revision
    reader.responses[UPSTREAM] = response(UPSTREAM, revoked=True)
    refetched = client.fetch(URI)
    assert refetched.upstream == "unknown"
    assert not refetched.revoked
    with pytest.warns(UserWarning, match="upstream"):
        assert refetched.for_use() == refetched.revision


def test_cached_revocation_does_not_disable_derived_revision() -> None:
    """Different verified bytes retain their own lifecycle state."""
    data = valid_metadata()
    data["provenance"].append(
        {**deepcopy(data["provenance"][0]), "action": "revised", "at": LATER, "parent": SOURCE.digest}
    )
    files, digest = build_revision(data)
    item = response(source=SOURCE)
    index = item.index.document()
    index["revisions"][digest] = index["revisions"].pop(index["default_revision_digest"])
    index["default_revision_digest"] = digest
    derived = replace(item, files=files, index=encode_index(index, STORE))
    reader = Reader(derived, response(UPSTREAM, revoked=True))
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(UPSTREAM,),
    )
    assert client.fetch(URI).for_use().digest == digest
    del reader.responses[UPSTREAM]
    refetched = client.fetch(URI)
    assert not refetched.revoked
    with pytest.warns(UserWarning, match="upstream"):
        assert refetched.for_use().digest == digest


@pytest.mark.parametrize("fault", ["missing-event", "wrong-parent", "rewritten-history"])
def test_accessible_source_rejects_invalid_derived_history(fault: str) -> None:
    """Reject contradicted lineage while preserving the inaccessible-source fallback."""
    data = valid_metadata()
    data["description"] = "Changed retry guidance"
    if fault != "missing-event":
        data["provenance"].append(
            {**deepcopy(data["provenance"][0]), "action": "revised", "at": LATER, "parent": SOURCE.digest}
        )
        if fault == "wrong-parent":
            data["provenance"][-1]["parent"] = "sha256:" + "0" * 64
        else:
            data["provenance"][0]["by"] = "github.com/other"
    files, digest = build_revision(data)
    item = response(source=SOURCE)
    document = item.index.document()
    document["revisions"][digest] = document["revisions"].pop(document["default_revision_digest"])
    document["default_revision_digest"] = digest
    derived = replace(item, files=files, index=encode_index(document, STORE))
    state = MemoryIndexState()
    reader = Reader(derived, response(UPSTREAM))
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        state,
        trusted_stores=(UPSTREAM, StoreUri("csp+https://github.com/origin/store")),
    )
    with pytest.raises(InvalidDataError, match="provenance"):
        client.fetch(URI)
    assert state.get(STORE, ID) is None

    del reader.responses[UPSTREAM]
    item = client.fetch(URI)
    assert item.upstream == "unknown"
    with pytest.warns(UserWarning, match="upstream"):
        assert item.for_use().digest == digest


def test_unlinked_identical_revision_does_not_inherit_revocation() -> None:
    """Identical bytes without a source claim do not share store lifecycle state."""
    reader = Reader(response(), response(UPSTREAM, revoked=True))
    client = Client(
        BackendStub(BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(UPSTREAM,),
    )
    client.fetch(SOURCE)
    assert client.fetch(URI).for_use().digest == SOURCE.digest


def test_warning_and_reason_exclude_backend_diagnostics() -> None:
    """Source faults expose bounded reasons rather than private dependency messages."""
    reader = Reader(response(source=SOURCE))

    def fetch(uri: CraftUri) -> FetchResult:
        if uri.store == UPSTREAM:
            raise UnavailableError("private token and hostname")
        return reader.fetch(uri)

    item = Client(
        BackendStub(BackendOperations(fetch=fetch), addressing=UriPrefixAddressing("csp+https://")),
        MemoryIndexState(),
        trusted_stores=(UPSTREAM,),
    ).fetch(URI)
    assert item.upstream_reason == "Unavailable"
    with pytest.warns(UserWarning, match="upstream state could not be verified") as warnings:
        assert item.for_use() == item.revision
    assert str(warnings[0].message) == ("upstream state could not be verified; using the verified local revision")


def test_out_of_scope_unchanged_source_leaves_upstream_unknown() -> None:
    """A source outside the configured address scope ends the revocation walk without failing use."""
    source = CraftUri(StoreUri("csp+other://bob/store"), ID, SOURCE.digest)
    reader = Reader(response(source=source))
    backend = BackendStub(
        operations=BackendOperations(fetch=reader.fetch), addressing=UriPrefixAddressing("csp+https://")
    )
    held = Client(backend, MemoryIndexState()).fetch(URI)
    assert held.upstream == "unknown"
    with pytest.warns(UserWarning, match="upstream state could not be verified"):
        assert held.for_use() == held.revision
