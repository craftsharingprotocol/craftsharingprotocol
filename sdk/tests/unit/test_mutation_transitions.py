"""Mutation acknowledgements preserve the reviewed index outside the requested change."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import ID, LATER, STAMP, STORE, URI, BackendStub, build_revision, response, valid_metadata
from test_client import Reader

from csp_sdk.backend import BackendOperations, LifecycleChange, LifecycleClear, MutationResult, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftIndex, encode_index

OTHER = "sha256:" + "b" * 64
EVENT = {"at": STAMP, "by": "github.com/alice", "reason": "Unsafe"}


def reviewed_index() -> CraftIndex:
    """Provide two revoked publications and an existing Craft deprecation."""
    document = response(revoked=True).index.document()
    document["deprecated"] = EVENT
    document["revisions"][OTHER] = {"published_at": STAMP, "by": "github.com/alice", "revoked": EVENT}
    return encode_index(document, STORE)


def acknowledgement(operation: str, previous: CraftIndex, *, clear: bool = False) -> dict:
    """Construct the operation's permitted index delta for adversarial mutation."""
    document = previous.document()
    document["updated_at"] = LATER
    if operation != "update":
        target, field = (
            (document, "deprecated")
            if operation == "deprecate"
            else (document["revisions"][previous.default_revision_digest], "revoked")
        )
        if clear:
            target.pop(field)
        else:
            target[field] = {**EVENT, "at": LATER, "reason": "Requested"}
    return document


def run_mutation(
    operation: str, previous: CraftIndex, document: dict, state: MemoryIndexState, *, clear: bool = False
) -> tuple[Callable[[], MutationResult], Mock, Mock]:
    """Expose a single mutation with a controlled acknowledgement and retirement callback."""
    uri = replace(URI, digest=previous.default_revision_digest) if operation == "revoke" else URI
    index = encode_index(document, STORE)
    action = Mock(return_value=MutationResult(uri, previous.default_revision_digest, index))
    retired = Mock()
    fetch_result = replace(response(), index=previous)
    operations = replace(BackendOperations(fetch=Reader(fetch_result).fetch), **{operation: action})
    client = Client(BackendStub(operations, addressing=UriPrefixAddressing("csp+https://")), state, invalid_ack=retired)
    concern = getattr(client, {"update": "updater", "deprecate": "deprecator", "revoke": "revoker"}[operation])
    args = (
        (uri, response().files, previous.digest)
        if operation == "update"
        else (
            uri,
            LifecycleClear("Review complete") if clear else LifecycleChange("Requested"),
            previous.digest,
        )
    )
    return lambda: getattr(concern, operation)(*args), action, retired


EARLIER = "2026-09-20T13:07:00.000Z"
ACCEPTED = [
    *((operation, "clear-other-revocation") for operation in ("update", "deprecate", "revoke")),
    *((operation, "add-revision") for operation in ("update", "deprecate", "revoke")),
    ("revoke", "select-other"),
    ("update", "clear-deprecation"),
    ("revoke", "clear-deprecation"),
    ("update", "clear-selected-revocation"),
    ("deprecate", "clear-selected-revocation"),
]
REJECTED = [
    ("update", "select-other"),
    ("deprecate", "select-other"),
    *((operation, "rollback") for operation in ("update", "deprecate", "revoke")),
]


def changed(operation: str, fault: str, previous: CraftIndex) -> dict:
    """Return the operation's acknowledgement with one further change."""
    document = acknowledgement(operation, previous)
    if fault == "clear-other-revocation":
        document["revisions"][OTHER].pop("revoked")
    elif fault == "add-revision":
        document["revisions"]["sha256:" + "c" * 64] = {"published_at": LATER, "by": "github.com/alice"}
    elif fault == "select-other":
        document["default_revision_digest"] = OTHER
    elif fault == "clear-deprecation":
        document.pop("deprecated")
    elif fault == "clear-selected-revocation":
        document["revisions"][previous.default_revision_digest].pop("revoked")
    else:
        document["updated_at"] = EARLIER
        if operation != "update":
            target = document if operation == "deprecate" else document["revisions"][previous.default_revision_digest]
            target["deprecated" if operation == "deprecate" else "revoked"]["at"] = EARLIER
    return document


@pytest.mark.parametrize(("operation", "fault"), REJECTED)
@pytest.mark.parametrize("cached", [False, True])
def test_acknowledgement_rejects_state_without_the_request(operation: str, fault: str, *, cached: bool) -> None:
    """A success that lacks the requested result or rolls back the reviewed index is retryable."""
    previous = reviewed_index()
    state = MemoryIndexState()
    if cached:
        state.accept(STORE, previous)
    mutate, action, retired = run_mutation(operation, previous, changed(operation, fault, previous), state)
    with pytest.raises(OperationError) as error:
        mutate()
    assert error.value.code == "TransportError"
    assert error.value.retryable
    assert state.get(STORE, ID) == (previous if cached else None)
    action.assert_called_once()
    retired.assert_called_once()


@pytest.mark.parametrize(("operation", "fault"), ACCEPTED)
@pytest.mark.parametrize("cached", [False, True])
def test_current_state_that_holds_the_request_is_accepted(operation: str, fault: str, *, cached: bool) -> None:
    """An identical retry returns current state, which may carry other changes made since the review."""
    previous = reviewed_index()
    state = MemoryIndexState()
    if cached:
        state.accept(STORE, previous)
    document = changed(operation, fault, previous)
    mutate, action, retired = run_mutation(operation, previous, document, state)
    result = mutate()
    assert result.index == encode_index(document, STORE) == state.get(STORE, ID)
    action.assert_called_once()
    retired.assert_not_called()


@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
@pytest.mark.parametrize("clear", [False, True])
@pytest.mark.parametrize("cached", [False, True])
def test_requested_transition_is_accepted(operation: str, *, clear: bool, cached: bool) -> None:
    """Requested lifecycle changes retain unrelated records and their revocations."""
    previous = reviewed_index()
    document = acknowledgement(operation, previous, clear=clear)
    state = MemoryIndexState()
    if cached:
        state.accept(STORE, previous)
    mutate, action, retired = run_mutation(operation, previous, document, state, clear=clear)
    result = mutate()
    assert state.get(STORE, ID) == result.index
    assert result.index.revisions[OTHER] == previous.revisions[OTHER]
    action.assert_called_once()
    retired.assert_not_called()


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
def test_external_review_does_not_require_matching_cached_index(operation: str, *, cached: bool) -> None:
    """A caller may review the expected index outside this Client instance."""
    previous = encode_index({**reviewed_index().document(), "updated_at": LATER}, STORE)
    state = MemoryIndexState()
    if cached:
        state.accept(STORE, response().index)
    document = acknowledgement(operation, previous)
    document["updated_at"] = "2026-09-23T13:07:00.000Z"
    if operation != "update":
        event = (
            document["deprecated"]
            if operation == "deprecate"
            else document["revisions"][previous.default_revision_digest]["revoked"]
        )
        event["at"] = document["updated_at"]
    mutate, _, _ = run_mutation(operation, previous, document, state)
    assert mutate().index == state.get(STORE, ID)


@pytest.mark.parametrize("fault", [None, "revoked", "source", "actor"])
def test_update_new_revision_and_rename(fault: str | None) -> None:
    """A new publication record is accepted once the update holds, whoever published it and however."""
    previous = reviewed_index()
    data = valid_metadata()
    data["name"] = "new-name"
    data["provenance"].append(
        {
            **deepcopy(data["provenance"][0]),
            "action": "revised",
            "at": LATER,
            "parent": previous.default_revision_digest,
        }
    )
    files, digest = build_revision(data)
    document = acknowledgement("update", previous)
    document["default_revision_digest"] = digest
    document["revisions"][digest] = {"published_at": LATER, "by": "github.com/alice"}
    if fault == "revoked":
        document["revisions"][digest]["revoked"] = EVENT
    elif fault == "source":
        document["revisions"][digest]["source"] = f"csp+https://github.com/bob/store#{ID}@{digest}"
    elif fault == "actor":
        document["revisions"][digest]["by"] = "github.com/other"
    state = MemoryIndexState()
    state.accept(STORE, previous)
    index = encode_index(document, STORE)
    action = Mock(return_value=MutationResult(URI, digest, index))
    retired = Mock()
    client = Client(
        BackendStub(
            BackendOperations(fetch=Reader().fetch, update=action), addressing=UriPrefixAddressing("csp+https://")
        ),
        state,
        invalid_ack=retired,
    )
    assert client.updater.update(URI, files, previous.digest).index == index
    assert state.get(STORE, ID) == index
    retired.assert_not_called()
    action.assert_called_once()
