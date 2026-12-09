"""Independent subprocesses exercise read-batch correlation and failure isolation."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from csp_sdk.backend import UriPrefixAddressing
from csp_sdk.client.transport import MAX_JSON_DEPTH, StdioRegistration, StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.rpc.discovery import LOCAL_LIMITS
from csp_sdk.rpc.methods import Method

INVALID_REQUEST = -32600
NOT_FOUND = 1001
PEER = r"""
import json, sys
from pathlib import Path
mode, log = sys.argv[1:]
for line in sys.stdin:
    document = json.loads(line)
    with Path(log).open("a") as stream:
        stream.write(line)
    if not isinstance(document, list):
        print(json.dumps({"jsonrpc": "2.0", "id": document["id"], "result": {}}), flush=True)
        continue
    if mode == "limit" and len(document) > 1:
        rejection = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        print(json.dumps(rejection), flush=True)
        continue
    replies = []
    for request in reversed(document):
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        if request["params"].get("fail"):
            reply["error"] = {"code": 1001, "message": "not-found", "data": {"extension": "opaque"}}
        else:
            reply["result"] = request["params"]
        replies.append(reply)
    if mode == "duplicate": replies[0]["id"] = replies[1]["id"]
    if mode == "missing": replies.pop()
    if mode == "foreign": replies[0]["id"] = 999
    if mode == "boolean": replies[0]["id"] = True
    if mode == "both": replies[0]["result"] = {}
    if mode == "bad-error": replies[0]["error"]["code"] = "invalid"
    if mode == "object": replies = replies[0]
    print(" " + json.dumps(replies, separators=(", ", ": ")) + " ", flush=True)
"""


def peer(tmp_path: Path, mode: str = "normal") -> StdioSession:
    """Launch a peer that returns reversed responses and injectable framing faults."""
    registration = StdioRegistration(
        addressing=UriPrefixAddressing("csp+demo://"),
        command=(sys.executable, "-u", "-c", PEER, mode, str(tmp_path / "requests")),
    )
    return StdioSession(registration)


@pytest.mark.parametrize("raw", [False, True])
def test_peer_batch_limit_keeps_connection_usable(tmp_path: Path, *, raw: bool) -> None:
    """A lower peer batch limit rejects the call while allowing a smaller retry."""
    session = peer(tmp_path, "limit")
    try:
        call = session.request_batch_raw if raw else session.request_batch
        with pytest.raises(OperationError) as error:
            call(Method.CRAFT_FETCH, [{}, {}])
        assert error.value.code == "ProtocolError"
        assert error.value.rpc_code == INVALID_REQUEST
        assert not error.value.retryable
        assert session.request_batch(Method.CRAFT_FETCH, [{}]) == [{}]
    finally:
        session.close()


@pytest.mark.parametrize("raw", [False, True])
def test_advertised_batch_limit_rejects_locally_before_sending(tmp_path: Path, *, raw: bool) -> None:
    """A batch above the backend's advertised cap is not sent and the connection stays usable."""
    advertised = replace(LOCAL_LIMITS, max_batch_items=2)
    session = peer(tmp_path)
    try:
        session.narrow_limits(advertised)
        session.narrow_limits(LOCAL_LIMITS)
        assert session.limits == advertised
        call = session.request_batch_raw if raw else session.request_batch
        with pytest.raises(OperationError) as error:
            call(Method.CRAFT_FETCH, [{}, {}, {}])
        assert error.value.code == "InvalidParameter"
        assert error.value.message == "Batch has 3 calls. The maximum is 2."
        assert not (tmp_path / "requests").exists()
        assert session.request_batch(Method.CRAFT_FETCH, [{}, {}]) == [{}, {}]
    finally:
        session.close()


def test_batch_keeps_raw_bytes_and_independent_errors(tmp_path: Path) -> None:
    """Accept reordered replies without raising an individual application failure."""
    session = peer(tmp_path)
    try:
        raw = session.request_batch_raw(Method.CRAFT_FETCH, [{"craft_uri": "good"}, {"fail": True}])
        replies = json.loads(raw)
        assert raw.startswith(b" [")
        assert raw.endswith(b" \n")
        assert [reply["id"] for reply in replies] == [1, 0]
        assert replies[0]["error"]["code"] == NOT_FOUND
        assert replies[0]["error"]["data"] == {"extension": "opaque"}
        assert replies[1]["result"] == {"craft_uri": "good"}
        assert session.request(Method.DISCOVER, {}) == {}
    finally:
        session.close()
    sent = json.loads((tmp_path / "requests").read_text().splitlines()[0])
    assert [request["id"] for request in sent] == [0, 1]
    assert {request["method"] for request in sent} == {Method.CRAFT_FETCH}


def test_decoded_batch_orders_results_and_retains_item_error(tmp_path: Path) -> None:
    """Application failures remain attributable after a peer reorders its responses."""
    session = peer(tmp_path)
    try:
        results = session.request_batch(Method.CRAFT_ASSET_FETCH, [{"path": "one"}, {"fail": True}, {"path": "three"}])
        assert results[0] == {"path": "one"}
        assert isinstance(results[1], OperationError)
        assert results[1].code == "NotFound"
        assert results[2] == {"path": "three"}
    finally:
        session.close()


def test_batch_request_accepts_maximum_nesting(tmp_path: Path) -> None:
    """Batch and response arrays count toward the same message depth bound."""
    params: dict[str, object] = {}
    for _ in range(MAX_JSON_DEPTH - 3):
        params = {"nested": params}
    session = peer(tmp_path)
    try:
        replies = json.loads(session.request_batch_raw(Method.CRAFT_FETCH, [params]))
        assert replies[0]["result"] == params
    finally:
        session.close()


@pytest.mark.parametrize("mode", ["duplicate", "missing", "foreign", "boolean", "both", "bad-error", "object"])
def test_malformed_batch_retires_connection(tmp_path: Path, mode: str) -> None:
    """Missing, duplicate, and malformed outcomes cannot be attributed to a caller."""
    session = peer(tmp_path, mode)
    try:
        with pytest.raises(OperationError) as caught:
            session.request_batch_raw(Method.CRAFT_FETCH, [{}, {"fail": True}])
        assert caught.value.code == "TransportError"
        with pytest.raises(OperationError, match="closed"):
            session.request(Method.DISCOVER, {})
    finally:
        session.close()


@pytest.mark.parametrize("method", [Method.CRAFT_PUBLISH, "future/write"])
def test_write_batch_is_rejected_before_sending(tmp_path: Path, method: str) -> None:
    """The read-batch transport never sends writes or unknown operations."""
    session = peer(tmp_path)
    try:
        with pytest.raises(OperationError) as caught:
            session.request_batch_raw(method, [{}])
        assert caught.value.code == "InvalidParameter"
        assert not (tmp_path / "requests").exists()
    finally:
        session.close()
