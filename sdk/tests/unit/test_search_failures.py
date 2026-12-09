"""Portable failure categories shared by storage implementations and connection routing."""

import pytest

from csp_sdk.backend import SearchFailure, SearchResult
from csp_sdk.errors import (
    BackendDetail,
    CspErrorCode,
    ErrorDetails,
    ErrorReason,
    InvalidParameterError,
    InvalidStoredDataError,
    NotFoundError,
    OperationError,
    PermissionDeniedError,
    Resource,
    ResourceKind,
    UnauthenticatedError,
    UnavailableError,
    UnsupportedSpecVersionError,
)
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc import _results as results
from csp_sdk.rpc.search_codec import decode_result


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (PermissionDeniedError("denied"), "PermissionDenied"),
        (InvalidStoredDataError("damaged"), "InvalidStoredData"),
        (InvalidDataError("index", "invalid"), "InvalidStoredData"),
        (IntegrityError("manifest", "mismatch", code="integrity_mismatch"), "InvalidStoredData"),
        (NotFoundError("missing store", resource=Resource(kind=ResourceKind.STORE)), "NotFound"),
        (NotFoundError("missing revision", resource=Resource(kind=ResourceKind.REVISION)), "Unavailable"),
        (NotFoundError("failed request"), "Unavailable"),
        (UnavailableError("dependency unavailable"), "Unavailable"),
        (UnsupportedSpecVersionError("unsupported version"), "Unavailable"),
        (CspError("dependency", "failed", code="dependency_failed"), "Unavailable"),
    ],
)
def test_search_failure_classification(error: CspError, code: str) -> None:
    """Corruption, access and operational failures retain one portable meaning."""
    store = StoreUri("csp+https://github.com/alice/store")
    result = SearchFailure.from_error(error, store)
    assert result.code == code
    assert result.store == store


@pytest.mark.parametrize(
    "error",
    [
        InvalidParameterError("invalid caller scope"),
        UnauthenticatedError("caller changed", reason=ErrorReason.AUTHENTICATION_CHANGED),
    ],
)
def test_call_failures_are_not_partial_results(error: OperationError) -> None:
    """Invalid requests and authentication changes fail the whole call."""
    with pytest.raises(OperationError) as caught:
        SearchFailure.from_error(error)
    assert caught.value is error


def test_failure_details_survive_strict_encoding_and_decoding() -> None:
    """A failure's resource and backend detail cross the wire intact."""
    details = ErrorDetails(
        reason=ErrorReason.FILE_MISMATCH,
        resource=Resource(kind=ResourceKind.FILE, path="references/a.md"),
        backend=BackendDetail(namespace="github", reason="rate_limited", metadata={"httpStatus": 429}),
    )
    result = SearchResult(
        errors=(
            SearchFailure(CspErrorCode.INVALID_STORED_DATA, StoreUri("csp+https://github.com/alice/store"), details),
        )
    )
    encoded = results.search(result)
    results.SEARCH.validate_python(encoded, strict=True)
    assert decode_result(encoded).errors == result.errors
