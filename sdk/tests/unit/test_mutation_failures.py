"""Direct client mutations end in success, a final error, or a retryable error, and never retry."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import BackendStub
from test_client import URI, Reader, response
from test_publication_ack import replacement

from csp_sdk.backend import BackendOperations, LifecycleChange, MutationResult, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import (
    NotFoundError,
    OperationError,
    PermissionDeniedError,
    PreconditionFailedError,
    UnavailableError,
)
from csp_sdk.model import CraftUri
from csp_sdk.model.errors import PublicationPolicyError

ROLES = {"publish": "publisher", "update": "updater", "deprecate": "deprecator", "revoke": "revoker"}
LIFECYCLE = LifecycleChange("Retired")
UPDATE_FILES = replacement(response(), None)[0]


def client_for(operation: str, action: Mock, retire: Mock | None = None) -> Client:
    """Bind one mutation to a direct client over the shared fixture."""
    operations = replace(BackendOperations(fetch=Reader(response()).fetch), **{operation: action})
    return Client(
        BackendStub(operations, addressing=UriPrefixAddressing("csp+https://")), MemoryIndexState(), invalid_ack=retire
    )


def arguments(operation: str, uri: CraftUri = URI) -> tuple:
    """Return a request whose intended result does not already hold."""
    fetched = response()
    return {
        "publish": (uri, fetched.files),
        "update": (uri, UPDATE_FILES, fetched.index.digest),
        "deprecate": (uri, LIFECYCLE, fetched.index.digest),
        "revoke": (CraftUri(uri.store, uri.id, fetched.index.default_revision_digest), LIFECYCLE, fetched.index.digest),
    }[operation]


@pytest.mark.parametrize("operation", list(ROLES))
@pytest.mark.parametrize(
    ("fault", "code", "retryable", "retired"),
    [
        ("exception", "TransportError", True, True),
        ("acknowledgement", "TransportError", True, True),
        ("none", "TransportError", True, True),
        ("policy", "InvalidSubmission", False, False),
        ("final-error", "PermissionDenied", False, False),
        ("unavailable", "Unavailable", True, False),
    ],
)
def test_direct_mutation_failures_are_final_or_retryable(
    operation: str, fault: str, code: str, *, retryable: bool, retired: bool
) -> None:
    """A backend's error keeps its finality; an unexpected exception or invalid answer is retryable."""
    fetched = response()
    committed = []

    def write(*_args: object) -> MutationResult | None:
        committed.append(operation)
        if fault == "exception":
            raise RuntimeError("private diagnostic")
        if fault == "policy":
            raise PublicationPolicyError("private", "private diagnostic", code="local_data")
        if fault == "final-error":
            raise PermissionDeniedError("private diagnostic")
        if fault == "unavailable":
            raise UnavailableError("private diagnostic")
        if fault == "none":
            return None
        return MutationResult(URI, "sha256:" + "0" * 64, fetched.index)

    action, retire = Mock(side_effect=write), Mock()
    handler = getattr(client_for(operation, action, retire), ROLES[operation])
    with pytest.raises(OperationError) as error:
        getattr(handler, operation)(*arguments(operation))
    assert (error.value.code, error.value.retryable) == (code, retryable)
    assert "outcome" not in error.value.public_data()
    assert "private" not in str(error.value.public_data())
    assert committed == [operation]
    action.assert_called_once()
    assert retire.call_count == int(retired)


def test_direct_precondition_rejection_is_final() -> None:
    """A confirmed precondition failure carries no outcome and invites no blind retry."""
    update = Mock(side_effect=PreconditionFailedError("changed"))
    client = client_for("update", update)
    with pytest.raises(OperationError) as error:
        client.updater.update(*arguments("update"))
    assert error.value.public_data() == {}
    assert not error.value.retryable
    update.assert_called_once()


@pytest.mark.parametrize(
    ("operation", "fault"),
    [
        *((operation, "scope") for operation in ROLES),
        *((operation, "review") for operation in ("update", "deprecate", "revoke")),
    ],
)
def test_rejections_before_a_write_are_final(operation: str, fault: str) -> None:
    """Scope and review failures happen before submission, so no write is sent or retired."""
    action, retire = Mock(), Mock()
    fetch = Reader(response()).fetch
    if fault == "review":
        fetch = Mock(side_effect=NotFoundError("no such craft"))
    operations = replace(BackendOperations(fetch=fetch), **{operation: action})
    client = Client(
        BackendStub(operations, addressing=UriPrefixAddressing("csp+https://")), MemoryIndexState(), invalid_ack=retire
    )
    uri = CraftUri.parse(str(URI).replace("csp+https:", "csp+other:")) if fault == "scope" else URI
    with pytest.raises(OperationError) as error:
        getattr(getattr(client, ROLES[operation]), operation)(*arguments(operation, uri))
    assert not error.value.retryable
    action.assert_not_called()
    retire.assert_not_called()
