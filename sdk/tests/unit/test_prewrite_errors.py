"""Portable errors before authoritative state can change."""

import pytest

from csp_sdk.backend.model_errors import confirmed_rejection
from csp_sdk.errors import CspErrorCode, ErrorDetails, OperationError, Resource, UnavailableError
from csp_sdk.model import PublicationPolicyError


def test_preserves_classification_and_context() -> None:
    """An operation error keeps its name and details through the phase boundary."""
    error = OperationError.from_code(
        CspErrorCode.PERMISSION_DENIED,
        "private storage diagnostic",
        details=ErrorDetails(resource=Resource(kind="store"), diagnostic_id="a" * 32),
    )

    with pytest.raises(OperationError) as caught, confirmed_rejection():
        raise error

    assert caught.value is error
    assert not caught.value.retryable
    assert caught.value.public_data() == {"resource": {"kind": "store"}, "diagnostic_id": "a" * 32}


def test_publication_policy_becomes_portable_rejection() -> None:
    """Policy failures carry their category without exposing private diagnostic text."""
    error = PublicationPolicyError("private/path", "private diagnostic", code="local_data")

    with pytest.raises(OperationError) as caught, confirmed_rejection():
        raise error

    assert caught.value.code == CspErrorCode.INVALID_SUBMISSION
    assert not caught.value.retryable
    assert caught.value.public_data() == {"reason": "local_data"}
    assert "private" not in str(caught.value)
    assert caught.value.__cause__ is error


def test_retryable_failure_remains_retryable() -> None:
    """An unconfirmed dependency failure cannot become a final rejection."""
    with pytest.raises(OperationError) as caught, confirmed_rejection():
        raise UnavailableError("Unconfirmed result")

    assert caught.value.retryable


def test_unexpected_failure_is_not_classified() -> None:
    """Programming failures retain their exception category."""
    with pytest.raises(TypeError), confirmed_rejection():
        raise TypeError("unexpected storage implementation failure")
