"""Every error is final or retryable by its code, and decoded peers keep bounded details."""

import json
from unittest.mock import Mock

import pytest

from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import CspErrorCode, OperationError
from csp_sdk.errors._codes import ERROR_NAMES

INTERNAL_ERROR = -32603
RETRYABLE = {CspErrorCode.UNAVAILABLE, CspErrorCode.TRANSPORT_ERROR}


class ErrorSession(StdioSession):
    """A response-only session with observable retirement."""

    def __init__(self) -> None:
        self._next_id = 1
        self.close = Mock()

    def decode_response(self, raw: bytes) -> object:
        """Decode one response without starting a backend process."""
        return self._response(raw)


def error_line(code: int, data: object = None, message: str = "remote failure") -> bytes:
    """Frame one JSON-RPC error response."""
    error = {"code": code, "message": message} | ({} if data is None else {"data": data})
    return json.dumps({"jsonrpc": "2.0", "id": 1, "error": error}).encode() + b"\n"


def decoded(code: int, data: object = None) -> OperationError:
    """Decode one error response and require that it leaves the session open."""
    session = ErrorSession()
    with pytest.raises(OperationError) as error:
        session.decode_response(error_line(code, data))
    session.close.assert_not_called()
    return error.value


@pytest.mark.parametrize("code", list(CspErrorCode))
def test_only_unavailable_and_transport_errors_are_retryable_by_name(code: CspErrorCode) -> None:
    """Every other generated error is final: the request changed nothing."""
    assert OperationError.from_code(code, "failed").retryable == (code in RETRYABLE)


@pytest.mark.parametrize("number", sorted(ERROR_NAMES))
def test_decoded_application_errors_keep_their_finality(number: int) -> None:
    """A peer's application error is retryable exactly when its name is Unavailable."""
    error = decoded(number)
    assert error.code == ERROR_NAMES[number]
    assert error.retryable == (error.code == CspErrorCode.UNAVAILABLE)


@pytest.mark.parametrize(
    ("number", "code", "retryable"),
    [
        (INTERNAL_ERROR, "RemoteError", True),
        (-32600, "ProtocolError", False),
        (-32601, "ProtocolError", False),
        (-32602, "InvalidParameter", False),
        (-32099, "RemoteError", False),
        (1999, "RemoteError", False),
    ],
)
def test_decoded_json_rpc_errors(number: int, code: str, *, retryable: bool) -> None:
    """Only an internal error may have been applied; protocol rejections and unknown codes are final."""
    error = decoded(number, {"diagnostic_id": "a" * 32})
    assert (error.code, error.rpc_code, error.retryable) == (code, number, retryable)


def test_remote_internal_error_is_retryable_when_built_directly() -> None:
    """The retryable internal error is identified by its JSON-RPC code, not its class."""
    error = OperationError.from_code("RemoteError", "Internal error")
    assert not error.retryable
    error.rpc_code = INTERNAL_ERROR
    assert error.retryable


@pytest.mark.parametrize(
    "data",
    [
        {"reason": "future_reason", "resource": {"kind": "craft"}, "diagnostic_id": "a" * 32},
        {"reason": "local_data", "outcome": "not_applied"},
        {"outcome": "unknown"},
    ],
)
def test_rpc_error_details_survive_decoding_without_an_outcome(data: dict) -> None:
    """Known details survive a JSON-RPC round trip, and a peer's outcome member is dropped."""
    error = decoded(1006, data)
    assert error.code == CspErrorCode.INVALID_SUBMISSION
    assert not error.retryable
    assert error.public_data() == {key: value for key, value in data.items() if key != "outcome"}


@pytest.mark.parametrize(
    "data",
    [
        {"reason": []},
        {"reason": "not a reason"},
        {"diagnostic_id": "private"},
        {"outcome": False, "reason": "local_data"},
    ],
)
def test_malformed_known_details_are_dropped(data: dict) -> None:
    """A malformed field is dropped without changing the error or its finality."""
    error = decoded(1006, data)
    assert error.code == CspErrorCode.INVALID_SUBMISSION
    assert not error.retryable
    assert set(error.public_data()) <= {"reason"}


@pytest.mark.parametrize(
    ("code", "data"),
    [
        (1006, {}),
        (1006, {"reason": "future_reason", "recovery": "retry"}),
        (1009, {"outcome": "not_applied"}),
        (-32099, ["extension"]),
        (INTERNAL_ERROR, {"diagnostic_id": "a" * 32}),
    ],
)
def test_forward_compatible_errors_keep_their_code(code: int, data: object) -> None:
    """New codes and details remain errors whose finality comes only from the code."""
    error = decoded(code, data)
    assert error.rpc_code == code
    assert error.retryable == (code in {1009, INTERNAL_ERROR})
    assert not {"recovery", "outcome"} & set(error.public_data())
    if code in {-32099, INTERNAL_ERROR}:
        assert error.code == "RemoteError"
        assert error.remote_data == data


@pytest.mark.parametrize("code", [-32004, -32015, -32099, 1016, 1999])
@pytest.mark.parametrize("reference", ["backend-reference", 42, {"nested": "extension"}])
def test_unknown_remote_details_do_not_become_transport_failures(code: int, reference: object) -> None:
    """Unfamiliar remote data does not have to satisfy CSP's detail schema."""
    data = {"diagnostic_id": reference, "outcome": "not_applied"}
    error = decoded(code, data)
    assert error.code == "RemoteError"
    assert error.rpc_code == code
    assert error.remote_data == data
    assert error.public_data() == {}
    assert not error.retryable
