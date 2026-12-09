"""The error contract: bounded details, typed errors, tolerant decoding, and one presentation."""

import logging
import pickle

import pytest

from csp_sdk.errors import (
    AlreadyExistsError,
    BackendDetail,
    ClientError,
    CspErrorCode,
    ErrorAction,
    ErrorDetails,
    ErrorReason,
    InvalidParameterError,
    InvalidStoredDataError,
    InvalidSubmissionError,
    NotFoundError,
    OperationError,
    Resource,
    ResourceKind,
    TransportError,
    UnavailableError,
    UnsupportedSchemeError,
    describe,
    document,
)
from csp_sdk.errors._codes import CLIENT_ERRORS, ERROR_ACTIONS, ERROR_NAMES
from csp_sdk.errors._details import MAX_METADATA
from csp_sdk.rpc.errors import ContractViolationError, encode


def test_details_preserve_new_values_and_only_public_fields() -> None:
    """Unfamiliar bounded values stay useful without serializing unknown members."""
    details = ErrorDetails.model_validate(
        {"reason": "future_reason", "resource": {"kind": "future_kind"}, "futureField": True, "stack": "private"}
    )
    assert details.public() == {"reason": "future_reason", "resource": {"kind": "future_kind"}}


@pytest.mark.parametrize(
    "data",
    [
        {"reason": "private message"},
        {"resource": {"kind": "x" * 65}},
        {"resource": {"kind": "file", "path": "a\nb"}},
        {"diagnostic_id": "a/path"},
        {"outcome": "unknown"},
        {"outcome": "not_applied"},
        {"retry_after": "soon"},
        {"retry_after": True},
        {"retry_after": -5},
        {"retry_after": 10**9},
        {"parameter": "/store_uris/01"},
        {"parameter": "/store_uris/99999999999999999"},
        {"parameter": "/metadata/curator/private.uri"},
        {"parameter": "/metadata/curator//uri"},
        {"parameter": "/metadata" + "/name" * 8},
        {"parameter": "craft"},
        {"backend": {"namespace": "GitHub", "reason": "rate_limited"}},
    ],
)
def test_details_reject_unbounded_or_malformed_context(data: dict) -> None:
    """A peer's unbounded or malformed field is dropped, never repaired."""
    assert ErrorDetails.decode(data) == ErrorDetails()


def test_decoding_keeps_each_valid_field_from_a_peer() -> None:
    """One malformed field from a newer or faulty peer never hides the rest of the error."""
    details = ErrorDetails.decode(
        {"reason": "Bad!", "resource": {"kind": "future_kind"}, "retry_after": 5, "parameter": "/craft_uri", "x": 1}
    )
    assert details.public() == {"resource": {"kind": "future_kind"}, "retry_after": 5, "parameter": "/craft_uri"}
    assert ErrorDetails.decode(["not", "an", "object"]) == ErrorDetails()


@pytest.mark.parametrize(
    "pointer", ["/store_uris/1", "/metadata/curator/uri", "/metadata/tags/0", "/revision/document"]
)
def test_parameter_pointer_survives_transport(pointer: str) -> None:
    """Preserve nested members and array positions from local authors and peers."""
    detail = ErrorDetails(parameter=pointer)
    assert detail.public() == {"parameter": pointer}
    assert ErrorDetails.decode(detail.public()).parameter == pointer


def test_backend_metadata_keeps_only_bounded_scalars() -> None:
    """Diagnostic values never fail the error that carries them, and unsafe text is dropped."""
    metadata = {"httpStatus": 403, "sso": True, "resetAt": "2026-11-01T15:04:05Z", "bad key": 1, "text": "has spaces"}
    metadata |= {f"extra{index}": index for index in range(10)}
    detail = BackendDetail(namespace="github", reason="rate_limited", metadata=metadata)
    assert detail.metadata is not None
    assert list(detail.metadata)[:3] == ["httpStatus", "sso", "resetAt"]
    assert len(detail.metadata) == MAX_METADATA
    assert "bad key" not in detail.metadata
    assert "text" not in detail.metadata


@pytest.mark.parametrize("code", list(CspErrorCode))
def test_every_error_name_has_a_class_and_an_action(code: CspErrorCode) -> None:
    """Rebuilding by name yields the typed class, which declares the client's next step."""
    error = OperationError.from_code(code, "Rejected")
    assert error.code == code
    assert type(error).code == code
    assert error.action == ERROR_ACTIONS[code]
    assert isinstance(error, ClientError) == (code in CLIENT_ERRORS)
    assert not (code in ERROR_NAMES.values() and code in CLIENT_ERRORS)


def test_base_classes_cannot_be_raised_directly() -> None:
    """Authors raise a typed error, so the name and its allowed details always agree."""
    with pytest.raises(TypeError, match="generated error class"):
        OperationError("Rejected")
    with pytest.raises(TypeError, match="generated error class"):
        ClientError("Rejected")


def test_no_error_carries_an_outcome() -> None:
    """Finality comes from the error name, so details have no outcome field and drop a peer's."""
    assert "outcome" not in ErrorDetails.model_fields
    decoded = ErrorDetails.decode({"outcome": "unknown", "reason": "future_reason"})
    assert decoded.public() == {"reason": "future_reason"}
    assert not hasattr(OperationError, "outcome")


@pytest.mark.parametrize("cls", sorted(set(OperationError._classes.values()), key=lambda cls: cls.code))  # noqa: SLF001
def test_generated_errors_reject_an_outcome_keyword(cls: type[OperationError]) -> None:
    """No generated constructor accepts the removed outcome keyword."""
    with pytest.raises(TypeError):
        cls("lost", outcome="unknown")  # type: ignore[call-arg]


class DamagedManifestError(InvalidStoredDataError):
    """A backend's own error class, at module scope so it pickles by reference."""


def test_errors_round_trip_through_pickle() -> None:
    """Structured failures survive process boundaries with their class, including a backend's own, and details."""
    error = DamagedManifestError(
        "bad manifest",
        reason=ErrorReason.MANIFEST_DIGEST_MISMATCH,
        resource=Resource(kind=ResourceKind.CRAFT_MANIFEST, path="craft_manifest.json"),
    )
    error.rpc_code = 1008
    copy = pickle.loads(pickle.dumps(error))  # noqa: S301  The test pickles its own object.
    assert type(copy) is DamagedManifestError
    assert copy.public_data() == error.public_data()
    assert (copy.message, copy.rpc_code) == ("bad manifest", 1008)


def test_presentation_names_context_backend_detail_and_next_step() -> None:
    """Every client renders the same facts the same way."""
    error = UnavailableError(
        "GitHub rate limit",
        retry_after=42,
        backend=BackendDetail(namespace="github", reason="rate_limited", metadata={"resetAt": "2026-11-01T15:04:05Z"}),
    )
    assert describe(error) == (
        "Unavailable: GitHub rate limit\n"
        "  github: rate_limited (resetAt=2026-11-01T15:04:05Z)\n"
        "  next: Minimum retry delay is 42 seconds. Follow the operation's recovery rules."
    )
    assert document(error) == {
        "code": "Unavailable",
        "action": "retry_later",
        "message": "GitHub rate limit",
        "retry_after": 42,
        "backend": {"namespace": "github", "reason": "rate_limited", "metadata": {"resetAt": "2026-11-01T15:04:05Z"}},
    }
    assert error.action == ErrorAction.RETRY_LATER
    assert "outcome" not in describe(TransportError("lost"))


def test_boundary_drops_and_logs_fields_the_contract_forbids(caplog: pytest.LogCaptureFixture) -> None:
    """Production keeps the actionable code and records what it removed."""
    error = NotFoundError.from_code(
        CspErrorCode.NOT_FOUND,
        "absent",
        details=ErrorDetails(reason="invalid_path", resource=Resource(kind="future_kind"), retry_after=3),
    )
    with caplog.at_level(logging.WARNING):
        code, message, data = encode(error)
    assert (code, message) == (1001, "not-found")
    assert data is not None
    assert set(data) == {"diagnostic_id"}
    assert data["diagnostic_id"] in caplog.text
    assert "reason, resource, retry_after" in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        OperationError.from_code("NotFound", "x", details=ErrorDetails(reason="invalid_path")),
        OperationError.from_code("AlreadyExists", "x", details=ErrorDetails(reason="invalid_data")),
        OperationError.from_code("InvalidStoredData", "x", details=ErrorDetails(parameter="/craft_uri")),
    ],
)
def test_strict_boundary_raises_on_contract_violations(error: OperationError) -> None:
    """Conformance suites fail loudly where production would drop the field."""
    with pytest.raises(ContractViolationError, match=error.code):
        encode(error, strict=True)


def test_boundary_encodes_parameters_and_client_errors() -> None:
    """Invalid parameters use the JSON-RPC code; client errors never cross the boundary."""
    rejected = InvalidParameterError("bad", reason=ErrorReason.INVALID_PATH, parameter="/path")
    expected = {"reason": "invalid_path", "parameter": "/path"}
    assert encode(rejected) == (-32602, "Invalid params", expected)
    assert encode(InvalidParameterError("bad")) == (-32602, "Invalid params", {"reason": "invalid_value"})
    scheme = UnsupportedSchemeError("no registration", reason=ErrorReason.BACKEND_SCOPE_MISMATCH)
    code, message, data = encode(scheme)
    assert (code, message) == (-32603, "Internal error")
    assert data is not None
    assert set(data) == {"diagnostic_id"}
    with pytest.raises(ContractViolationError, match="UnsupportedScheme"):
        encode(scheme, strict=True)


def test_typed_policy_errors_carry_only_their_reasons() -> None:
    """A typed error serializes exactly the bounded context it was given."""
    error = InvalidSubmissionError(
        "local data", reason=ErrorReason.LOCAL_DATA, resource=Resource(kind=ResourceKind.FILE, path="a/preferences.yml")
    )
    assert error.public_data() == {"reason": "local_data", "resource": {"kind": "file", "path": "a/preferences.yml"}}
    assert encode(error, strict=True) == (1006, "invalid-submission", error.public_data())


def test_identity_conflict_encodes_as_already_exists() -> None:
    """Craft ID conflicts carry the resource kind without a reason."""
    error = AlreadyExistsError("Craft ID already exists", resource=Resource(kind=ResourceKind.CRAFT))
    assert encode(error, strict=True) == (1002, "already-exists", {"resource": {"kind": "craft"}})
