"""The RPC boundary keeps each error's meaning, logs what it withholds, and fails strict suites."""

import logging
import re
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import RPC_STORE as STORE
from helpers import RPC_URI as URI
from helpers import BackendStub, RpcResolution, RpcRetrieval
from test_parameter_errors import valid_params
from test_server import _call

from csp_sdk.backend import BackendOperations, SearchFailure, SearchResult, UriPrefixAddressing, stored, submitted
from csp_sdk.errors import (
    BackendDetail,
    CspErrorCode,
    ErrorDetails,
    ErrorReason,
    InvalidParameterError,
    OperationError,
    PreconditionFailedError,
    RemoteError,
    Resource,
    ResourceKind,
    UnauthenticatedError,
    UnavailableError,
    UnsupportedSchemeError,
)
from csp_sdk.model.craft_document import complete_craft_document
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError
from csp_sdk.model.identity import NAME, StoreUri
from csp_sdk.model.revision import File, Manifest, file_resource, verify_file
from csp_sdk.model.store import validate_store
from csp_sdk.rpc import _results as results
from csp_sdk.rpc.dispatch import Dispatcher
from csp_sdk.rpc.errors import ContractViolationError
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.search_codec import decode_result

UNAUTHENTICATED = 1010
INVALID_SUBMISSION = 1006
INTERNAL_ERROR = -32603
ROUNDED_UP = 2


@pytest.fixture
def operations() -> BackendOperations:
    """Provide read operations over a valid demo store."""
    return BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve)


def test_store_validation_keeps_errors_that_are_not_parameter_rejections(operations: BackendOperations) -> None:
    """A credential failure while validating an address stays a credential failure, not a bad parameter."""

    class Addressing(UriPrefixAddressing):
        def validate_store(self, _store: StoreUri) -> None:
            """Reject every store as if the saved login changed."""
            raise UnauthenticatedError("login changed", reason=ErrorReason.AUTHENTICATION_CHANGED)

    dispatcher = Dispatcher(BackendStub(operations=operations, addressing=Addressing("csp+demo://")))
    error = _call(dispatcher, "stores/resolve", {"store_uri": str(STORE)})["error"]
    assert error["code"] == UNAUTHENTICATED
    assert error["data"] == {"reason": "authentication_changed"}


WITHHELD = [
    pytest.param(PreconditionFailedError("private"), id="unlisted"),
    pytest.param(UnsupportedSchemeError("private"), id="client-error"),
    pytest.param(RemoteError("private"), id="withheld"),
    pytest.param(RuntimeError("credential-value-for-redaction-test"), id="unexpected"),
]


def request(call: str) -> tuple[str, str, dict]:
    """Return the method, operation field, and valid parameters of a read or a mutation."""
    if call == "read":
        return "crafts/fetch", "fetch", {"craft_uri": str(URI)}
    return "crafts/publish", "publish", valid_params(Method.CRAFT_PUBLISH)


@pytest.mark.parametrize("raised", WITHHELD)
@pytest.mark.parametrize("call", ["read", "mutation"])
def test_withheld_error_is_a_retryable_internal_error_with_only_a_diagnostic(
    operations: BackendOperations, caplog: pytest.LogCaptureFixture, raised: Exception, call: str
) -> None:
    """A read and a mutation report an error they may not send in the same way, and never claim an outcome."""
    method, field, params = request(call)
    stub = BackendStub(
        operations=replace(operations, **{field: Mock(side_effect=raised)}),
        addressing=UriPrefixAddressing("csp+demo://"),
    )
    with caplog.at_level(logging.WARNING):
        error = _call(Dispatcher(stub), method, params)["error"]
    assert (error["code"], error["message"]) == (INTERNAL_ERROR, "Internal error")
    assert set(error["data"]) == {"diagnostic_id"}
    assert re.fullmatch(r"[0-9a-f]{32}", error["data"]["diagnostic_id"])
    assert error["data"]["diagnostic_id"] in caplog.text
    assert str(raised) not in caplog.text
    if isinstance(raised, OperationError):
        with pytest.raises(ContractViolationError, match=raised.code):
            Dispatcher(stub, strict=True).call(method, params)


@pytest.mark.parametrize("call", ["read", "mutation"])
def test_errors_sent_across_the_boundary_carry_no_outcome(operations: BackendOperations, call: str) -> None:
    """Every sent error is final or retryable by its code alone, on a read and on a mutation."""
    method, field, params = request(call)
    raised = [
        UnavailableError("busy", retry_after=5),
        InvalidParameterError("bad", reason=ErrorReason.INVALID_VALUE),
        UnauthenticatedError("login changed", reason=ErrorReason.AUTHENTICATION_CHANGED),
    ]
    for error in raised:
        stub = BackendStub(
            operations=replace(operations, **{field: Mock(side_effect=error)}),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
        data = _call(Dispatcher(stub, strict=True), method, params)["error"].get("data", {})
        assert "outcome" not in data


def test_strict_search_encoding_rejects_contract_violations() -> None:
    """Search failures pass through the same strict boundary as call errors."""
    failure = SearchFailure(CspErrorCode.INVALID_STORED_DATA, STORE, ErrorDetails(reason="local_data"))
    result = SearchResult(errors=(failure,))
    with pytest.raises(ContractViolationError, match="InvalidStoredData"):
        results.search(result, strict=True)
    assert "reason" not in str(results.search(result))


def test_backend_scope_rejection_always_carries_a_reason(operations: BackendOperations) -> None:
    """A third-party scope check that names no reason still sends an actionable Invalid params."""

    class Addressing(UriPrefixAddressing):
        def validate_store(self, _store: StoreUri) -> None:
            """Reject every store without a reason."""
            raise InvalidParameterError("outside owner")

    dispatcher = Dispatcher(BackendStub(operations=operations, addressing=Addressing("csp+demo://")))
    error = _call(dispatcher, "stores/resolve", {"store_uri": str(STORE)})["error"]
    assert error == {
        "code": -32602,
        "message": "Invalid params",
        "data": {"reason": "invalid_value", "parameter": "/store_uri"},
    }


@pytest.mark.parametrize(("number", "store"), [(1005, "csp+demo://example/store"), (1013, None), (-32603, None)])
def test_unfamiliar_search_failure_keeps_the_rest_of_the_result(number: int, store: str | None) -> None:
    """A failure code a search cannot carry counts as unavailable instead of discarding every hit."""
    data = {"resource": {"kind": "store"}, "backend": {"namespace": "github", "reason": "rate_limited"}, "reason": "x"}
    failure = {"error": {"code": number, "message": "m", "data": data}} | ({"store": store} if store else {})
    decoded = decode_result({"hits": [], "skipped": [], "errors": [failure]})
    assert decoded.errors[0].code == CspErrorCode.UNAVAILABLE
    assert decoded.errors[0].details.public() == {
        "resource": {"kind": "store"},
        "backend": {"namespace": "github", "reason": "rate_limited"},
    }


def test_backend_wide_failure_drops_reasons_unavailable_cannot_carry() -> None:
    """Restating a store failure for a whole backend keeps only facts every code may carry."""
    failure = SearchFailure(
        CspErrorCode.INVALID_STORED_DATA,
        STORE,
        ErrorDetails(reason=ErrorReason.FILE_MISMATCH, resource=Resource(kind=ResourceKind.FILE, path="a/b.md")),
    )
    restated = failure.backend_wide()
    assert (restated.code, restated.store) == (CspErrorCode.UNAVAILABLE, None)
    assert restated.details.public() == {"resource": {"kind": "file", "path": "a/b.md"}}


def test_model_reasons_outside_the_vocabulary_are_dropped_not_raised() -> None:
    """A malformed model code can never replace the error it describes."""
    error = stored(CspError("x", "detail", code="Not-A-Reason"))
    assert error.code == CspErrorCode.INVALID_STORED_DATA
    assert error.reason is None


def test_submitted_validation_names_the_field_without_echoing_its_value() -> None:
    """A rejected store name says which field failed and the rule, not the submitted text."""
    document = {
        "csp_spec": "0.19.0",
        "uri": "csp+demo://example/store",
        "name": "ServiceNow team lessons (test)",
        "description": "Shared operational knowledge",
        "guidelines": "Review before use",
        "tags": ["operations"],
        "curator": {"uri": "example.com/alice"},
    }
    with pytest.raises(InvalidDataError) as raised:
        validate_store(dump(document), StoreUri(document["uri"]))

    error = submitted(raised.value)

    assert error.code == CspErrorCode.INVALID_SUBMISSION
    # The protocol spec does not allow `parameter` on InvalidSubmission.
    assert error.details.parameter is None
    assert "name" in str(error)
    assert "csp_store.json: name: " in str(error)
    assert f"name: must fully match {NAME}" in str(error)
    assert "ServiceNow" not in str(error)
    assert "name" not in str(stored(raised.value))


def test_submitted_minted_field_is_named() -> None:
    """An authored CRAFT.md that sets a minted field is told which field to remove."""
    authored = b"---\ncsp_spec: 0.19.0\nname: example\n---\nBody.\n"
    with pytest.raises(InvalidDataError) as raised:
        complete_craft_document(
            authored, identity="craft_example", by="example.com/alice", at="2026-01-01T00:00:00Z", environment={}
        )

    error = submitted(raised.value)

    assert "must not set csp_spec" in str(error)


def test_schema_invalid_submission_crosses_a_strict_boundary(operations: BackendOperations) -> None:
    """A CRAFT.md that fails its schema stays InvalidSubmission over strict RPC, with only fields that error allows.

    The document is an opaque string to the request schema, so only content validation can reject it.
    """
    publish = Mock()
    stub = BackendStub(operations=replace(operations, publish=publish), addressing=UriPrefixAddressing("csp+demo://"))
    params = valid_params(Method.CRAFT_PUBLISH)
    params["revision"]["document"] = params["revision"]["document"].replace(
        'name: "retry-helper"', 'name: "Retry Helper"'
    )

    error = _call(Dispatcher(stub, strict=True), Method.CRAFT_PUBLISH, params)["error"]

    assert error["code"] == INVALID_SUBMISSION
    assert "parameter" not in error.get("data", {})
    publish.assert_not_called()


@pytest.mark.parametrize("key", ["x" * 400, "first\nsecond"])
def test_submitted_extra_key_detail_is_bounded(key: str) -> None:
    """An extra input's key appears in the validation location, so its detail is flattened and truncated."""
    document = {
        "csp_spec": "0.19.0",
        "uri": "csp+demo://example/store",
        "name": "example-store",
        "description": "Shared operational knowledge",
        "guidelines": "Review before use",
        "tags": ["operations"],
        "curator": {"uri": "example.com/alice"},
        key: "extra",
    }
    with pytest.raises(InvalidDataError) as raised:
        validate_store(dump(document), StoreUri(document["uri"]))

    error = submitted(raised.value)

    assert key not in str(error)
    assert "\n" not in str(error)
    if key.startswith("x"):
        assert "…" in str(error)
    else:
        assert "first second" in str(error)


def test_a_path_too_long_to_report_keeps_its_resource_kind() -> None:
    """Revision paths have no length limit, so diagnostic context drops the path instead of failing the read."""
    assert file_resource("references/" + "a/" * 600 + "x.md") == Resource(kind=ResourceKind.FILE)


def test_unlisted_file_failure_never_names_the_requested_path() -> None:
    """Only manifest-listed files may appear in resource.path."""
    manifest = Manifest("sha256:" + "0" * 64, {})
    with pytest.raises(IntegrityError) as error:
        verify_file(File("secret/.env", b"x"), manifest)
    assert error.value.resource == Resource(kind=ResourceKind.FILE)


def test_diagnostic_values_never_fail_their_error() -> None:
    """Authored values are repaired or dropped instead of replacing the error they describe."""
    detail = BackendDetail(
        namespace="GitHub", reason="rate_limited", metadata={"remaining": 0.5, "reset": None, "n": 2}
    )
    error = UnavailableError("busy", retry_after=0, backend=detail)
    assert error.retry_after == 1
    assert error.backend == BackendDetail(namespace="github", reason="rate_limited", metadata={"n": 2})
    assert UnavailableError("busy", retry_after=1.5).retry_after == ROUNDED_UP
    assert UnavailableError("busy", retry_after=float("inf")).retry_after is None
    assert InvalidParameterError("bad", parameter="/files/01/path").details.parameter == "/files"
    assert InvalidParameterError("bad", parameter="store_uri").details.parameter == "/store_uri"
    assert InvalidParameterError("bad", parameter="").details.parameter is None


def test_generated_errors_can_be_subclassed_and_rebuilt_without_side_effects() -> None:
    """Backend authors subclass errors, and rebuilding one never changes the caller's details."""

    class RateLimitedError(UnavailableError):
        """A backend's own name for a rate limit."""

    assert RateLimitedError("busy").code == CspErrorCode.UNAVAILABLE
    assert RateLimitedError("busy").retryable
    details = ErrorDetails()
    OperationError.from_code(CspErrorCode.NOT_FOUND, "absent", details=details).details.reason = "future_reason"
    assert details.reason is None
