"""Publication acknowledgements bind requested inputs and retained history."""

import json
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import ID, LATER, STORE, URI, BackendStub, build_revision, response, valid_metadata

from csp_sdk.backend import BackendOperations, FetchResult, LifecycleChange, MutationResult, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model import CraftIndex, CraftUri, RevisionFiles, StoreUri, encode_index
from csp_sdk.model.errors import InvalidDataError

ACTOR = "github.com/bob"
SOURCE = CraftUri(StoreUri("csp+https://github.com/alice/upstream"), ID, "sha256:" + "a" * 64)
OTHER_SOURCE = replace(SOURCE, store=StoreUri("csp+https://github.com/alice/other"))


def test_first_publication_rejects_a_legacy_index_name() -> None:
    """An acknowledgement using the legacy index field is invalid."""
    submitted = response()
    document = {**submitted.index.document(), "name": "unexpected-name"}
    result = MutationResult(
        URI, submitted.index.default_revision_digest, replace(submitted.index, raw=json.dumps(document).encode())
    )
    state, retired = MemoryIndexState(), Mock()
    client = Client(
        BackendStub(
            BackendOperations(fetch=Mock(), publish=Mock(return_value=result)),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
        invalid_ack=retired,
    )
    with pytest.raises(OperationError) as error:
        client.publisher.publish(URI, submitted.files)
    assert error.value.code == "TransportError"
    assert state.get(STORE, ID) is None
    retired.assert_called_once()


def first_publication(fault: str) -> CraftIndex:
    """Return the first publication index with one unrequested change."""
    submitted = response()
    document = submitted.index.document()
    event = {"at": document["updated_at"], "by": ACTOR, "reason": "Unrequested"}
    if fault == "extra-revision":
        document["revisions"]["sha256:" + "b" * 64] = {"published_at": event["at"], "by": ACTOR}
    elif fault == "deprecation":
        document["deprecated"] = event
    else:
        document["revisions"][submitted.index.default_revision_digest]["revoked"] = event
    return encode_index(document, STORE)


def test_first_publication_rejects_an_unrequested_revision() -> None:
    """Creating one revision cannot introduce another publication."""
    submitted = response()
    index = first_publication("extra-revision")
    write = Mock(return_value=MutationResult(URI, index.default_revision_digest, index))
    state, retired = MemoryIndexState(), Mock()
    client = Client(
        BackendStub(BackendOperations(fetch=Mock(), publish=write), addressing=UriPrefixAddressing("csp+https://")),
        state,
        invalid_ack=retired,
    )
    with pytest.raises(OperationError) as error:
        client.publisher.publish(URI, submitted.files)
    assert error.value.code == "TransportError"
    assert error.value.retryable
    assert state.get(STORE, ID) is None
    write.assert_called_once()
    retired.assert_called_once()


@pytest.mark.parametrize("fault", ["deprecation", "revocation"])
def test_first_publication_accepts_later_lifecycle_state(fault: str) -> None:
    """An identical retried publication returns the current index, which may since carry lifecycle state."""
    submitted = response()
    index = first_publication(fault)
    write = Mock(return_value=MutationResult(URI, index.default_revision_digest, index))
    state, retired = MemoryIndexState(), Mock()
    client = Client(
        BackendStub(BackendOperations(fetch=Mock(), publish=write), addressing=UriPrefixAddressing("csp+https://")),
        state,
        invalid_ack=retired,
    )
    assert client.publisher.publish(URI, submitted.files).index == index
    assert state.get(STORE, ID) == index
    retired.assert_not_called()


def test_first_publication_accepts_server_times_and_equivalent_index_encoding() -> None:
    """Backend-owned timestamps and JSON formatting remain valid."""
    submitted = response(stamp=LATER)
    document = submitted.index.document()
    index = replace(submitted.index, raw=json.dumps(document, indent=2).encode())
    state = MemoryIndexState()
    write = Mock(return_value=MutationResult(URI, index.default_revision_digest, index))
    client = Client(
        BackendStub(BackendOperations(fetch=Mock(), publish=write), addressing=UriPrefixAddressing("csp+https://")),
        state,
    )
    result = client.publisher.publish(URI, submitted.files)
    assert result.index.document() == document
    assert state.get(STORE, ID) == result.index


def replacement(previous: FetchResult, source: CraftUri | None) -> tuple[RevisionFiles, MutationResult]:
    """Build a new revision and the independently specified resulting publication."""
    data = valid_metadata()
    data["description"] = "Bound retries with a new revision"
    data["provenance"].append(
        {
            **deepcopy(data["provenance"][0]),
            "action": "revised",
            "at": LATER,
            "parent": previous.index.default_revision_digest,
        }
    )
    files, selected = build_revision(data)
    index = previous.index.document()
    record = {"published_at": LATER, "by": ACTOR}
    if source is not None:
        record["source"] = str(source)
    index["revisions"][selected] = record
    index.update({"default_revision_digest": selected, "updated_at": LATER})
    return files, MutationResult(URI, selected, encode_index(index, STORE))


PUBLICATION_FAULTS = ["missing-actor", "missing-source", "changed-source", "unexpected-source"]


def contradicted(operation: str, fault: str) -> tuple[FetchResult, CraftUri | None, RevisionFiles, MutationResult]:
    """Return a reviewed Craft and a success whose new publication record contradicts the request."""
    previous = response()
    source = None if fault == "unexpected-source" else SOURCE
    files, result = replacement(previous, source)
    index = result.index.document()
    if operation == "publish":
        index["revisions"] = {result.revision: index["revisions"][result.revision]}
    record = index["revisions"][result.revision]
    if fault == "actor":
        record["by"] = "github.com/mallory"
    elif fault == "missing-actor":
        del record["by"]
    elif fault == "missing-source":
        del record["source"]
    else:
        record["source"] = str(OTHER_SOURCE)
    return previous, source, files, replace(result, index=replace(result.index, raw=json.dumps(index).encode()))


@pytest.mark.parametrize(
    ("operation", "fault"),
    [*(("publish", fault) for fault in PUBLICATION_FAULTS), ("update", "missing-actor")],
)
def test_invalid_publication_acknowledgement_does_not_advance_state(
    operation: str, fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A success that does not hold the requested publication is retryable and retires its transport once."""
    previous, source, files, result = contradicted(operation, fault)
    state = MemoryIndexState()
    if operation == "update":
        state.accept(STORE, previous.index)
    observed = state.get(STORE, ID)
    accept = Mock(wraps=state.accept)
    monkeypatch.setattr(state, "accept", accept)
    fetch = Mock(side_effect=AssertionError("a reviewed index does not need another fetch"))
    write = Mock(return_value=result)
    retired = Mock()
    client = Client(
        BackendStub(
            replace(BackendOperations(fetch=fetch), **{operation: write}),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
        invalid_ack=retired,
    )
    action = client.publisher.publish if operation == "publish" else client.updater.update
    args = (URI, files, source) if operation == "publish" else (URI, files, previous.index.digest, source)
    with pytest.raises(OperationError) as error:
        action(*args)
    assert error.value.code == "TransportError"
    assert error.value.retryable
    assert state.get(STORE, ID) == observed
    accept.assert_not_called()
    fetch.assert_not_called()
    write.assert_called_once()
    retired.assert_called_once()


@pytest.mark.parametrize("fault", ["missing-source", "changed-source", "unexpected-source"])
def test_update_accepts_current_state_that_selects_the_submitted_revision(fault: str) -> None:
    """The intended update result holds whoever published the revision, so an identical retry is accepted."""
    previous, source, files, result = contradicted("update", fault)
    state = MemoryIndexState()
    state.accept(STORE, previous.index)
    write, retired = Mock(return_value=result), Mock()
    client = Client(
        BackendStub(BackendOperations(fetch=Mock(), update=write), addressing=UriPrefixAddressing("csp+https://")),
        state,
        invalid_ack=retired,
    )
    accepted = client.updater.update(URI, files, previous.index.digest, source)
    assert accepted.index.raw == result.index.raw
    assert state.get(STORE, ID) == accepted.index
    retired.assert_not_called()


@pytest.mark.parametrize("operation", ["publish", "update"])
@pytest.mark.parametrize("source", [None, SOURCE])
def test_new_publication_accepts_the_requested_actor_and_source(operation: str, source: CraftUri | None) -> None:
    """Publication actors describe the store event rather than content authorship."""
    previous = response()
    files, result = replacement(previous, source)
    state = MemoryIndexState()
    if operation == "update":
        state.accept(STORE, previous.index)
    else:
        index = result.index.document()
        index["revisions"] = {result.revision: index["revisions"][result.revision]}
        result = replace(result, index=encode_index(index, STORE))
    write = Mock(return_value=result)
    retired = Mock()
    client = Client(
        BackendStub(
            replace(BackendOperations(fetch=Mock()), **{operation: write}),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
        invalid_ack=retired,
    )
    if operation == "publish":
        accepted = client.publisher.publish(URI, files, source)
    else:
        accepted = client.updater.update(URI, files, previous.index.digest, source)
    assert accepted.index.revisions[result.revision].by == ACTOR
    assert accepted.index.revisions[result.revision].source == source
    assert state.get(STORE, ID) == result.index
    write.assert_called_once()
    retired.assert_not_called()


@pytest.mark.parametrize("cached", [False, True])
def test_reselection_preserves_original_publication_with_different_requested_inputs(*, cached: bool) -> None:
    """Returning to a revoked historical revision retains its original publication."""
    original = response(source=SOURCE, revoked=True)
    current_files, current = replacement(original, None)
    previous = replace(original, index=current.index, files=current_files)
    data = current.index.document()
    data.update(
        {"default_revision_digest": original.index.default_revision_digest, "updated_at": "2026-09-23T13:07:00.000Z"}
    )
    selected = original.index.default_revision_digest
    result = MutationResult(URI, selected, encode_index(data, STORE))
    state = MemoryIndexState()
    if cached:
        state.accept(STORE, previous.index)
    fetch = Mock(return_value=previous)
    write = Mock(return_value=result)
    client = Client(
        BackendStub(BackendOperations(fetch=fetch, update=write), addressing=UriPrefixAddressing("csp+https://")), state
    )
    accepted = client.updater.update(URI, original.files, previous.index.digest, OTHER_SOURCE)
    assert accepted.index.revisions[selected] == original.index.revisions[selected]
    assert fetch.call_count == (0 if cached else 1)
    write.assert_called_once_with(URI, original.files, previous.index.digest, OTHER_SOURCE)
    assert state.get(STORE, ID) == result.index


@pytest.mark.parametrize("fault", ["unavailable", "invalid-read", "stale-precondition"])
def test_uncached_update_read_failure_precedes_write(fault: str) -> None:
    """A failed preflight sends no write and retires no connection."""
    previous = response()
    fetch = Mock(return_value=previous)
    expected = previous.index.digest
    files = replacement(previous, None)[0]
    if fault == "unavailable":
        fetch.side_effect = UnavailableError("read failed")
    elif fault == "invalid-read":
        fetch.return_value = replace(previous, index=replace(previous.index, raw=b"{}"))
    else:
        expected = "sha256:" + "0" * 64
    write = Mock()
    retired = Mock()
    state = MemoryIndexState()
    client = Client(
        BackendStub(BackendOperations(fetch=fetch, update=write), addressing=UriPrefixAddressing("csp+https://")),
        state,
        invalid_ack=retired,
    )
    with pytest.raises((OperationError, InvalidDataError)) as error:
        client.updater.update(URI, files, expected)
    if fault == "unavailable":
        assert error.value.code == "Unavailable"
        assert error.value.retryable
    elif fault == "stale-precondition":
        assert error.value.code == "PreconditionFailed"
        assert not error.value.retryable
    assert state.get(STORE, ID) is None
    write.assert_not_called()
    retired.assert_not_called()


@pytest.mark.parametrize("fault", ["actor", "source", "time", "missing", "timestamp"])
def test_uncached_update_rejects_invalid_successor(fault: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The preflight snapshot protects history even before the client has accepted an index."""
    previous = response(source=SOURCE, revoked=True)
    files, result = replacement(previous, OTHER_SOURCE)
    index = result.index.document()
    original = index["revisions"][previous.index.default_revision_digest]
    if fault == "actor":
        original["by"] = ACTOR
    elif fault == "source":
        original["source"] = str(OTHER_SOURCE)
    elif fault == "time":
        original["published_at"] = LATER
    elif fault == "revocation":
        del original["revoked"]
    elif fault == "timestamp":
        index["updated_at"] = previous.index.updated_at
    else:
        del index["revisions"][previous.index.default_revision_digest]
    result = replace(result, index=encode_index(index, STORE))
    state = MemoryIndexState()
    accept = Mock(wraps=state.accept)
    monkeypatch.setattr(state, "accept", accept)
    write = Mock(return_value=result)
    retired = Mock()
    client = Client(
        BackendStub(
            BackendOperations(fetch=Mock(return_value=previous), update=write),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
        invalid_ack=retired,
    )
    with pytest.raises(OperationError) as error:
        client.updater.update(URI, files, previous.index.digest, OTHER_SOURCE)
    assert error.value.code == "TransportError"
    assert error.value.retryable
    assert state.get(STORE, ID) is None
    accept.assert_not_called()
    write.assert_called_once()
    retired.assert_called_once()


@pytest.mark.parametrize("fault", ["rollback", "conflicting-time"])
def test_preflight_cannot_authorize_a_write_from_older_known_state(fault: str) -> None:
    """A precondition token does not override a newer accepted index."""
    original = response()
    _, latest = replacement(original, None)
    if fault == "conflicting-time":
        old = {**original.index.document(), "updated_at": latest.index.updated_at}
        original = replace(original, index=encode_index(old, STORE))
    state = MemoryIndexState()
    state.accept(STORE, latest.index)
    write = Mock()
    retired = Mock()
    client = Client(
        BackendStub(
            BackendOperations(fetch=Mock(return_value=original), update=write),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
        invalid_ack=retired,
    )
    with pytest.raises(InvalidDataError):
        client.updater.update(URI, original.files, original.index.digest)
    assert state.get(STORE, ID) == latest.index
    write.assert_not_called()
    retired.assert_not_called()


@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
@pytest.mark.parametrize("fault", ["actor", "publication-time", "source", "missing-revision"])
def test_newer_preflight_retains_known_history_before_any_write(operation: str, fault: str) -> None:
    """External review cannot authorize a write from rewritten accepted history."""
    original = response(source=SOURCE)
    document = original.index.document()
    retained = "sha256:" + "b" * 64
    document["revisions"][retained] = {"published_at": document["updated_at"], "by": ACTOR}
    known = encode_index(document, STORE)
    document["updated_at"] = LATER
    record = document["revisions"][known.default_revision_digest]
    if fault == "actor":
        record["by"] = ACTOR
    elif fault == "publication-time":
        record["published_at"] = LATER
    elif fault == "source":
        record["source"] = str(OTHER_SOURCE)
    else:
        del document["revisions"][retained]
    preflight = encode_index(document, STORE)
    state = MemoryIndexState()
    state.accept(STORE, known)
    fetch = Mock(side_effect=lambda uri: replace(original, uri=uri, index=preflight))
    write, retired = Mock(), Mock()
    client = Client(
        BackendStub(
            replace(BackendOperations(fetch=fetch), **{operation: write}),
            addressing=UriPrefixAddressing("csp+https://"),
        ),
        state,
        invalid_ack=retired,
    )

    def mutate() -> MutationResult:
        if operation == "update":
            return client.updater.update(URI, original.files, preflight.digest)
        uri = URI if operation == "deprecate" else replace(URI, digest=known.default_revision_digest)
        role = client.deprecator if operation == "deprecate" else client.revoker
        return getattr(role, operation)(uri, None, preflight.digest)

    with pytest.raises(InvalidDataError):
        mutate()
    assert state.get(STORE, ID) == known
    fetch.assert_called_once()
    write.assert_not_called()
    retired.assert_not_called()


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
@pytest.mark.parametrize("fault", ["unavailable", "invalid-read", "stale-precondition", "rollback"])
def test_lifecycle_preflight_failure_precedes_write(operation: str, fault: str) -> None:
    """External review tokens cannot bypass failed or rolled-back baseline validation."""
    previous = response()
    fetch = Mock(side_effect=lambda uri: replace(previous, uri=uri))
    expected = previous.index.digest
    state = MemoryIndexState()
    if fault == "unavailable":
        fetch.side_effect = UnavailableError("read failed")
    elif fault == "invalid-read":
        previous = replace(previous, index=replace(previous.index, raw=b"{}"))
    elif fault == "stale-precondition":
        expected = "sha256:" + "0" * 64
    else:
        state.accept(STORE, response(stamp=LATER).index)
    write, retired = Mock(), Mock()
    operations = replace(BackendOperations(fetch=fetch), **{operation: write})
    client = Client(BackendStub(operations, addressing=UriPrefixAddressing("csp+https://")), state, invalid_ack=retired)
    concern = client.deprecator if operation == "deprecate" else client.revoker
    uri = URI if operation == "deprecate" else replace(URI, digest=previous.index.default_revision_digest)
    with pytest.raises((OperationError, InvalidDataError)) as error:
        getattr(concern, operation)(uri, LifecycleChange("Retired"), expected)
    if fault in {"unavailable", "stale-precondition"}:
        assert error.value.retryable == (fault == "unavailable")
    write.assert_not_called()
    retired.assert_not_called()
