"""Clients accept the current state of an identical retry and still reject answers that do not hold."""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from helpers import ID, LATER, STORE, URI, BackendStub, response
from test_publication_ack import replacement

from csp_sdk.backend import BackendOperations, FetchResult, LifecycleChange, MutationResult, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import NotFoundError, PreconditionFailedError, Resource, ResourceKind, TransportError
from csp_sdk.model import CraftIndex, CraftUri, RevisionFiles, encode_index
from csp_sdk.model.publication import first_publication_holds, lifecycle_holds, prepare_revision, selection_holds

PUBLISHER = "github.com/publisher"
ACTOR = "github.com/bob"
RETIRED = LifecycleChange("Retired")
OPERATIONS = ["publish", "update", "deprecate", "revoke"]
STALE = "sha256:" + "0" * 64
NEWER = "2026-09-23T13:07:00.000Z"


@dataclass(frozen=True)
class Scenario:
    """One mutation: the Craft before it, the committed result, and how to send it."""

    before: FetchResult | None
    after: CraftIndex
    files: RevisionFiles
    uri: CraftUri
    holds: Callable[[CraftIndex], bool]


def lifecycle(index: CraftIndex, uri: CraftUri) -> CraftIndex:
    """Apply the requested deprecation or revocation at LATER."""
    data = index.document()
    target = data if uri.digest is None else data["revisions"][uri.digest]
    target["deprecated" if uri.digest is None else "revoked"] = {"at": LATER, "by": ACTOR, **RETIRED.document()}
    data["updated_at"] = LATER
    return encode_index(data, STORE)


def scenario(operation: str) -> Scenario:
    """Build the reviewed and committed states for one operation."""
    published = response()
    if operation == "publish":
        revision = prepare_revision(published.files, ID)
        return Scenario(
            None,
            published.index,
            published.files,
            URI,
            lambda index: first_publication_holds(index, revision, PUBLISHER),
        )
    if operation == "update":
        files, result = replacement(published, None)
        revision = prepare_revision(files, ID)
        return Scenario(published, result.index, files, URI, lambda index: selection_holds(index, revision))
    uri = URI if operation == "deprecate" else CraftUri(STORE, ID, published.index.default_revision_digest)
    return Scenario(
        published,
        lifecycle(published.index, uri),
        published.files,
        uri,
        lambda index: lifecycle_holds(index, uri, RETIRED.document()),
    )


class IdempotentStore:
    """Commit a mutation once, answer a request whose result holds with the current index, and lose answers."""

    def __init__(self, case: Scenario, *, lose: int = 0, answer: CraftIndex | None = None) -> None:
        self.case, self.lose, self.answer = case, lose, answer
        self.current = case.before.index if case.before is not None else None
        self.writes = 0

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Return the current index with the files the scenario submits or retains."""
        if self.current is None:
            raise NotFoundError("absent", resource=Resource(kind=ResourceKind.CRAFT))
        before = self.case.before
        retained = before is not None and self.current.default_revision_digest in before.index.revisions
        return FetchResult(uri, self.current, before.files if before is not None and retained else self.case.files)

    def mutate(self, uri: CraftUri, expected: str | None) -> MutationResult:
        """Apply the scenario once under its precondition; answer a settled request with current state."""
        self.writes += 1
        if self.answer is not None:
            return self._result(uri, self.answer)
        if self.current is None or not self.case.holds(self.current):
            if expected is not None and (self.current is None or expected != self.current.digest):
                raise PreconditionFailedError("stale")
            self.current = self.case.after
        if self.lose:
            self.lose -= 1
            raise ConnectionError("answer lost")
        return self._result(uri, self.current)

    def _result(self, uri: CraftUri, index: CraftIndex) -> MutationResult:
        digest = uri.digest or index.default_revision_digest
        return MutationResult(uri, digest, index)

    def operations(self) -> BackendOperations:
        """Bind every write to the scenario."""
        return BackendOperations(
            fetch=self.fetch,
            publish=lambda uri, _files, _source=None: self.mutate(uri, None),
            update=lambda uri, _files, expected, _source=None: self.mutate(uri, expected),
            deprecate=lambda uri, _state, expected: self.mutate(uri, expected),
            revoke=lambda uri, _state, expected: self.mutate(uri, expected),
        )


def send(client: Client, operation: str, case: Scenario, expected: str) -> MutationResult:
    """Send the scenario's request through the matching client."""
    if operation == "publish":
        return client.publisher.publish(case.uri, case.files)
    if operation == "update":
        return client.updater.update(case.uri, case.files, expected)
    role = client.deprecator if operation == "deprecate" else client.revoker
    return getattr(role, operation)(case.uri, RETIRED, expected)


def bind(store: IdempotentStore, state: MemoryIndexState, retired: list[int] | None = None) -> Client:
    """Connect a verifying client to the fake store."""
    backend = BackendStub(store.operations(), addressing=UriPrefixAddressing("csp+https://"))
    return Client(backend, state, invalid_ack=(lambda: retired.append(1)) if retired is not None else None)


@pytest.mark.parametrize("fresh", [False, True], ids=["same-client", "fresh-client"])
@pytest.mark.parametrize("operation", OPERATIONS)
def test_identical_retry_after_a_lost_answer_is_accepted(operation: str, *, fresh: bool) -> None:
    """A retryable failure leaves the change unknown, and resending the identical request is safe."""
    case = scenario(operation)
    store = IdempotentStore(case, lose=1)
    state = MemoryIndexState()
    expected = case.before.index.digest if case.before is not None else STALE
    if case.before is not None:
        state.accept(STORE, case.before.index)
    with pytest.raises(TransportError) as lost:
        send(bind(store, state), operation, case, expected)
    assert lost.value.retryable
    assert store.current == case.after
    retry_state = MemoryIndexState() if fresh else state
    result = send(bind(store, retry_state), operation, case, expected)
    assert result.index == case.after
    assert retry_state.get(STORE, ID) == case.after
    assert store.writes == 2  # noqa: PLR2004


@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
def test_fresh_client_sends_a_settled_request_with_a_stale_digest(operation: str) -> None:
    """A client that reviews current state where the result holds sends the request instead of failing first."""
    case = scenario(operation)
    store = IdempotentStore(case)
    store.current = case.after
    state = MemoryIndexState()
    result = send(bind(store, state), operation, case, STALE)
    assert result.index == case.after
    assert state.get(STORE, ID) == case.after
    assert store.writes == 1


@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
def test_stale_digest_without_the_result_fails_before_the_write(operation: str) -> None:
    """A stale review whose current state does not hold the result is a final precondition failure."""
    case = scenario(operation)
    store = IdempotentStore(case)
    with pytest.raises(PreconditionFailedError) as error:
        send(bind(store, MemoryIndexState()), operation, case, STALE)
    assert not error.value.retryable
    assert store.writes == 0


def unrelated(operation: str, case: Scenario) -> CraftIndex:
    """Return a valid later index that does not hold the intended result."""
    if operation == "publish":
        data = case.after.document()
        data["revisions"][data["default_revision_digest"]]["source"] = (
            f"csp+https://github.com/other/store#{ID}@{data['default_revision_digest']}"
        )
        return encode_index(data, STORE)
    assert case.before is not None
    data = case.before.index.document()
    data["updated_at"] = LATER
    if operation == "revoke":
        data["deprecated"] = {"at": LATER, "by": ACTOR, **RETIRED.document()}
    return encode_index(data, STORE)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_answer_that_does_not_hold_the_result_is_retryable(operation: str) -> None:
    """A success whose state lacks the requested change retires the transport and leaves state unchanged."""
    case = scenario(operation)
    store = IdempotentStore(case, answer=unrelated(operation, case))
    state, retired = MemoryIndexState(), []
    expected = case.before.index.digest if case.before is not None else STALE
    if case.before is not None:
        state.accept(STORE, case.before.index)
    with pytest.raises(TransportError) as error:
        send(bind(store, state, retired), operation, case, expected)
    assert error.value.retryable
    assert retired == [1]
    assert state.get(STORE, ID) == (case.before.index if case.before is not None else None)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_answer_that_rolls_back_the_reviewed_index_is_retryable(operation: str) -> None:
    """Current state that holds the result yet precedes the reviewed index cannot be accepted."""
    case = scenario(operation)
    reviewed = encode_index({**case.after.document(), "updated_at": NEWER}, STORE)
    store = IdempotentStore(case, answer=case.after)
    store.current = reviewed
    state, retired = MemoryIndexState(), []
    state.accept(STORE, reviewed)
    with pytest.raises(TransportError) as error:
        send(bind(store, state, retired), operation, case, reviewed.digest)
    assert error.value.retryable
    assert retired == [1]
    assert state.get(STORE, ID) == reviewed


def test_scenarios_commit_the_requested_change() -> None:
    """Each scenario's committed index holds its result, and the state before it does not."""
    for operation in OPERATIONS:
        case = scenario(operation)
        assert case.holds(case.after)
        assert case.before is None or not case.holds(case.before.index)
