"""Expected failures keep their meaning without exposing backend diagnostics."""

import json
import sys
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import RPC_URI as URI
from helpers import BackendStub, RpcResolution, RpcRetrieval
from test_server import INVALID_PARAMS, _call

from csp_sdk.backend import BackendOperations, UriPrefixAddressing
from csp_sdk.client import StdioRegistration
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import (
    ErrorDetails,
    InvalidParameterError,
    InvalidStoredDataError,
    NotFoundError,
    OperationError,
    Resource,
    UnavailableError,
)
from csp_sdk.model.errors import IntegrityError, InvalidDataError, PublicationPolicyError
from csp_sdk.model.errors import UnsupportedSpecVersionError as UnsupportedModelVersionError
from csp_sdk.rpc.dispatch import Dispatcher
from csp_sdk.rpc.errors import ContractViolationError
from csp_sdk.rpc.wire import encode_publication

NOT_FOUND = 1001
INVALID_SUBMISSION = 1006


@pytest.fixture
def operations() -> BackendOperations:
    """Provide independent readable operations for failure injection."""
    return BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (UnavailableError("private"), 1009),
        (NotFoundError("private"), 1001),
        (InvalidStoredDataError("private"), 1008),
        (InvalidDataError("private", "private"), 1008),
        (IntegrityError("private", "private", code="file_mismatch"), 1008),
        (UnsupportedModelVersionError("private", "unsupported", code="unsupported_spec_version"), 1005),
    ],
)
@pytest.mark.parametrize("method", ["crafts/fetch", "stores/resolve"])
def test_read_failure_mapping(operations: BackendOperations, error: Exception, code: int, method: str) -> None:
    """Single-resource reads preserve failure categories without positional data."""
    fetch, resolve = Mock(side_effect=error), Mock(side_effect=error)
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(operations, fetch=fetch, resolve=resolve),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    params = {"craft_uri": str(URI)} if method == "crafts/fetch" else {"store_uri": str(URI.store)}
    response = _call(dispatcher, method, params)
    assert response["error"]["code"] == code
    assert "result" not in response
    assert "private" not in str(response)
    assert response["error"].get("data", {}).get("reason") != "backend_scope_mismatch"
    if isinstance(error, OperationError) and error.code == "NotFound":
        assert not response["error"].get("data")


@pytest.mark.parametrize(
    ("store", "reason"),
    [("csp+other://example/store", "backend_scope_mismatch"), ("not-a-uri", "invalid_store_uri")],
)
def test_store_address_rejection_precedes_resolution(operations: BackendOperations, store: str, reason: str) -> None:
    """Routing and syntax failures identify the correction without invoking resolution."""
    resolve = Mock()
    response = _call(
        Dispatcher(
            BackendStub(operations=replace(operations, resolve=resolve), addressing=UriPrefixAddressing("csp+demo://"))
        ),
        "stores/resolve",
        {"store_uri": store},
    )
    error = response["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["message"] == "Invalid params"
    assert error["data"]["reason"] == reason
    assert error["data"]["resource"]["kind"] == "store"
    assert error["data"] == {"reason": reason, "resource": {"kind": "store"}, "parameter": "/store_uri"}
    resolve.assert_not_called()


def test_scope_rejection_precedes_publication(operations: BackendOperations) -> None:
    """A valid revision cannot reach publication through the wrong registered backend."""
    publish = Mock()
    params = {
        "craft_uri": str(URI).replace("demo:", "other:"),
        **encode_publication(operations.fetch(URI).files),
    }
    response = _call(
        Dispatcher(
            BackendStub(operations=replace(operations, publish=publish), addressing=UriPrefixAddressing("csp+demo://"))
        ),
        "crafts/publish",
        params,
    )
    assert response["error"]["code"] == INVALID_PARAMS
    assert response["error"]["data"] == {
        "reason": "backend_scope_mismatch",
        "resource": {"kind": "store"},
        "parameter": "/craft_uri",
    }
    publish.assert_not_called()


@pytest.mark.parametrize("method", ["crafts/publish", "crafts/update"])
def test_invalid_revision_is_rejected_before_backend(operations: BackendOperations, method: str) -> None:
    """Content integrity failures cannot reach a backend write."""
    write = Mock()
    params = {"craft_uri": str(URI), "revision": {"document": "a"}}
    if method == "crafts/update":
        params["expected_index_digest"] = operations.fetch(URI).index.digest
    response = _call(
        Dispatcher(
            BackendStub(
                operations=replace(operations, publish=write, update=write),
                addressing=UriPrefixAddressing("csp+demo://"),
            )
        ),
        method,
        params,
    )
    assert response["error"]["code"] == INVALID_SUBMISSION
    write.assert_not_called()


@pytest.mark.parametrize("method", ["crafts/publish", "crafts/update"])
def test_policy_rejection_is_not_an_internal_error(operations: BackendOperations, method: str) -> None:
    """Publication policy rejection is a final InvalidSubmission with its policy reason."""
    write = Mock(side_effect=PublicationPolicyError("private", "private", code="local_data"))
    params = {
        "craft_uri": str(URI),
        **encode_publication(operations.fetch(URI).files),
    }
    if method == "crafts/update":
        params["expected_index_digest"] = operations.fetch(URI).index.digest
    response = _call(
        Dispatcher(
            BackendStub(
                operations=replace(operations, publish=write, update=write),
                addressing=UriPrefixAddressing("csp+demo://"),
            )
        ),
        method,
        params,
    )
    assert response["error"] == {
        "code": INVALID_SUBMISSION,
        "message": "invalid-submission",
        "data": {"reason": "local_data"},
    }
    write.assert_called_once()


def test_backend_error_mapping(operations: BackendOperations) -> None:
    """Backend parameter errors retain their public meaning."""
    write = Mock(side_effect=InvalidParameterError("private"))
    response = _call(
        Dispatcher(
            BackendStub(operations=replace(operations, publish=write), addressing=UriPrefixAddressing("csp+demo://"))
        ),
        "crafts/publish",
        {"craft_uri": str(URI), **encode_publication(operations.fetch(URI).files)},
    )
    assert response["error"]["code"] == INVALID_PARAMS
    assert "private" not in str(response)


@pytest.mark.parametrize(
    ("number", "reason", "kind"),
    [
        (-32602, "craft_uri_revision_required", "revision"),
        (-32602, "not_in_revision", "craft_index"),
        (1001, None, "store"),
        (1001, None, "craft"),
        (1001, None, "revision"),
        (1001, None, "file"),
        (1001, "future_lookup", "future_resource"),
        (1006, "future_validation", "future_resource"),
    ],
)
def test_stdio_preserves_public_reason_and_existing_details(number: int, reason: str | None, kind: str) -> None:
    """Transport retains standard error details and ignores unknown response fields."""
    data = {"resource": {"kind": kind}, "unknown": "ignored"}
    if reason is not None:
        data["reason"] = reason
    source = (
        "import json, sys\n"
        "data = json.loads(sys.argv[1])\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    error = {'code': int(sys.argv[2]), 'message': 'Request failed', 'data': data}\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'error': error}), flush=True)\n"
    )
    session = StdioSession(
        StdioRegistration(
            addressing=UriPrefixAddressing("csp+demo://"),
            command=(sys.executable, "-c", source, json.dumps(data), str(number)),
        )
    )
    try:
        with pytest.raises(OperationError) as failure:
            session.request("crafts/assets/fetch", {"craft_uri": str(URI), "path": "CRAFT.md"})
        assert (
            failure.value.code
            == {INVALID_PARAMS: "InvalidParameter", 1001: "NotFound", 1006: "InvalidSubmission"}[number]
        )
        assert failure.value.rpc_code == number
        expected = {"resource": {"kind": kind}}
        if reason is not None:
            expected["reason"] = reason
        assert not failure.value.retryable
        assert failure.value.public_data() == expected
    finally:
        session.close()


@pytest.mark.parametrize(
    ("field", "value"), [("reason", "private_custom_value"), ("resource", Resource(kind="private_custom_value"))]
)
def test_dispatch_drops_invalid_context_attached_after_construction(
    operations: BackendOperations, field: str, value: object
) -> None:
    """Mutated details cannot bypass the contract, and the client keeps the actionable code."""
    error = NotFoundError("private")
    setattr(error.details, field, value)
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(operations, fetch=Mock(side_effect=error)), addressing=UriPrefixAddressing("csp+demo://")
        )
    )
    response = _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI)})
    assert response["error"]["code"] == NOT_FOUND
    assert set(response["error"]["data"]) == {"diagnostic_id"}
    strict = Dispatcher(
        BackendStub(
            operations=replace(operations, fetch=Mock(side_effect=error)), addressing=UriPrefixAddressing("csp+demo://")
        ),
        strict=True,
    )
    with pytest.raises(ContractViolationError):
        strict.call("crafts/fetch", {"craft_uri": str(URI)})


def test_dispatch_drops_uncatalogued_remote_context_from_backend(operations: BackendOperations) -> None:
    """A backend relaying a newer peer's reason cannot emit an undeclared vocabulary."""
    error = OperationError.from_code("NotFound", "private", details=ErrorDetails(reason="future_reason"))
    dispatcher = Dispatcher(
        BackendStub(
            operations=replace(operations, fetch=Mock(side_effect=error)), addressing=UriPrefixAddressing("csp+demo://")
        )
    )
    response = _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI)})
    assert response["error"]["code"] == NOT_FOUND
    assert set(response["error"]["data"]) == {"diagnostic_id"}
