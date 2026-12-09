"""Local request failures leave the backend connection usable."""

import subprocess
from functools import partial
from pathlib import Path

import pytest
from helpers import assert_reaped, registration

from csp_sdk.client.transport import MAX_JSON_DEPTH, StdioSession
from csp_sdk.errors import OperationError


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {"not-json"}])
@pytest.mark.parametrize("method", ["echo", "crafts/publish"])
def test_unserializable_request_is_not_sent(
    tmp_path: Path, children: list[subprocess.Popen[bytes]], value: object, method: str
) -> None:
    """Invalid local input never reaches the peer or retires its connection."""
    session = StdioSession(registration(tmp_path, "normal"))
    try:
        with pytest.raises(OperationError) as error:
            session.request(method, {"value": value})
        assert error.value.code == "InvalidParameter"
        assert not error.value.retryable
        assert session.request("echo", {"text": "still connected"}) == {"text": "still connected"}
    finally:
        session.close()
    assert (tmp_path / "requests").read_text() == "echo\n"
    assert_reaped(tmp_path, children)


@pytest.mark.parametrize("cycle", [False, True])
@pytest.mark.parametrize("batch", [False, True])
def test_invalid_nesting_is_rejected_before_capture(
    tmp_path: Path, children: list[subprocess.Popen[bytes]], *, cycle: bool, batch: bool
) -> None:
    """Cyclic or excessive nesting fails locally before request capture."""
    params: dict[str, object] = {}
    if cycle:
        params["self"] = params
    else:
        for _ in range(MAX_JSON_DEPTH - (2 if batch else 1)):
            params = {"nested": params}
    captures: list[bytes] = []
    session = StdioSession(registration(tmp_path, "normal"))
    send = (
        partial(session.request_batch_raw, "crafts/fetch", [params], on_sent=captures.append)
        if batch
        else partial(session.request_raw, "echo", params, on_sent=captures.append)
    )
    try:
        with pytest.raises(OperationError) as error:
            send()
        assert error.value.code == "InvalidParameter"
        assert not error.value.retryable
        assert captures == []
        assert session.request("echo", {}) == {}
    finally:
        session.close()
    assert (tmp_path / "requests").read_text() == "echo\n"
    assert_reaped(tmp_path, children)


def test_single_request_accepts_maximum_nesting(tmp_path: Path) -> None:
    """The complete request envelope counts toward the transport depth bound."""
    params: dict[str, object] = {}
    for _ in range(MAX_JSON_DEPTH - 2):
        params = {"nested": params}
    session = StdioSession(registration(tmp_path, "normal"))
    try:
        assert session.request("echo", params) == params
    finally:
        session.close()
