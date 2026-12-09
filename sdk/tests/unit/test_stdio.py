"""Real subprocess peers exercise transport boundaries independently of server dispatch."""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from helpers import ID, assert_peer_started, assert_reaped, registration

from csp_sdk.backend import UriPrefixAddressing
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.client import transport as transport_module
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.discovery import LOCAL_LIMITS
from csp_sdk.rpc.dispatch import INVALID_PARAMS


@pytest.mark.parametrize("mode", ["normal", "partial"])
def test_discovery_exposes_only_supported_operations(
    tmp_path: Path, mode: str, children: list[subprocess.Popen[bytes]]
) -> None:
    """Read-only and publish-only backends omit every unsupported operation."""
    with connect_stdio(
        {"demo": registration(tmp_path, mode)},
        MemoryIndexState(),
        trusted_stores=(StoreUri("csp+demo://example/store"),),
    ) as client:
        assert (client.publisher is not None) == (mode == "partial")
        assert client.updater is None
        assert client.deprecator is None
        assert client.revoker is None
        assert client.search is None
        assert client.store_search is None
    assert (tmp_path / "requests").read_text() == "rpc.discover\n"
    assert_reaped(tmp_path, children)


@pytest.mark.parametrize("mode", ["version", "missing"])
def test_discovery_rejects_incompatible_backends_and_cleans_up(
    tmp_path: Path, mode: str, children: list[subprocess.Popen[bytes]]
) -> None:
    """Reject unsupported binding minors or missing required methods before operations."""
    with (
        pytest.raises(OperationError) as error,
        connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()),
    ):
        pytest.fail("incompatible backend was accepted")
    assert error.value.code == ("UnsupportedRpcVersion" if mode == "version" else "MissingRequiredMethod")
    assert_reaped(tmp_path, children)


@pytest.mark.parametrize(
    "mode",
    [
        "invalid-json",
        "bad-id",
        "boolean-id",
        "unterminated",
        "utf8",
        "duplicate",
        "both",
        "constant",
        "nested",
        "eof",
        "timeout",
        "oversize",
    ],
)
def test_mutation_transport_failure_is_retryable_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, children: list[subprocess.Popen[bytes]]
) -> None:
    """Every unconfirmed mutation retires the connection and sends the write only once."""
    if mode == "oversize":
        monkeypatch.setattr(transport_module, "MAX_MESSAGE_BYTES", 1024)
    session = StdioSession(registration(tmp_path, mode), timeout=1.0)
    try:
        assert_peer_started(tmp_path, children)
        with pytest.raises(OperationError) as error:
            session.request("crafts/publish", {})
        assert error.value.code == "TransportError"
        assert error.value.retryable
        with pytest.raises(OperationError, match="closed"):
            session.request("crafts/publish", {})
    finally:
        session.close()
    assert (tmp_path / "requests").read_text() == "crafts/publish\n"
    assert_reaped(tmp_path, children)


def test_internal_error_response_is_retryable_and_keeps_session(
    tmp_path: Path, children: list[subprocess.Popen[bytes]]
) -> None:
    """A confirmed -32603 response is a retryable remote error that leaves the connection open."""
    session = StdioSession(registration(tmp_path, "unknown-error"), timeout=1.0)
    try:
        assert_peer_started(tmp_path, children)
        with pytest.raises(OperationError) as error:
            session.request("crafts/publish", {})
        assert (error.value.code, error.value.rpc_code) == ("RemoteError", -32603)
        assert error.value.retryable
        assert "outcome" not in error.value.public_data()
        with pytest.raises(OperationError) as second:
            session.request("crafts/publish", {})
        assert second.value.code == "TransportError"
    finally:
        session.close()
    assert (tmp_path / "requests").read_text() == "crafts/publish\ncrafts/publish\n"


def test_read_timeout_is_transport_error(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """A timed-out read reports a transport failure and reaps the backend."""
    session = StdioSession(registration(tmp_path, "timeout"), timeout=1.0)
    assert_peer_started(tmp_path, children)
    with pytest.raises(OperationError) as error:
        session.request("crafts/fetch", {})
    assert error.value.code == "TransportError"
    assert_reaped(tmp_path, children)


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("known-error", "PermissionDenied"),
        ("invalid-params", "InvalidParameter"),
        ("invalid-request", "ProtocolError"),
        ("missing-method", "ProtocolError"),
    ],
)
def test_known_application_error_retains_protocol_code(
    tmp_path: Path, mode: str, code: str, children: list[subprocess.Popen[bytes]]
) -> None:
    """A confirmed protocol rejection keeps its stable name for callers."""
    session = StdioSession(registration(tmp_path, mode))
    try:
        with pytest.raises(OperationError) as error:
            session.request("crafts/publish", {})
        assert error.value.code == code
        assert not error.value.retryable
    finally:
        session.close()
    assert_reaped(tmp_path, children)


def test_stderr_diagnostics_cannot_block_or_corrupt_response(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], children: list[subprocess.Popen[bytes]]
) -> None:
    """Large inherited stderr output is separate from framed stdout messages."""
    session = StdioSession(registration(tmp_path, "stderr"))
    try:
        assert session.request("echo", {"text": "hello\nworld"}) == {"text": "hello\nworld"}
    finally:
        session.close()
    assert "diagnostic" in capfd.readouterr().err
    assert_reaped(tmp_path, children)


def test_unregistered_scheme_never_reaches_backend(tmp_path: Path) -> None:
    """A remote URI cannot switch the local command's registered scheme."""
    with connect_stdio({"demo": registration(tmp_path, "normal")}, MemoryIndexState()) as client:
        with pytest.raises(OperationError) as error:
            client.fetch(CraftUri(StoreUri("csp+other://team/store"), ID))
        assert error.value.code == "UnsupportedScheme"
        assert error.value.reason == "backend_scope_mismatch"
        assert error.value.details.resource.kind == "store"
    assert (tmp_path / "requests").read_text() == "rpc.discover\n"


@pytest.mark.parametrize(
    ("store", "reason"),
    [("csp+other://example/store", "backend_scope_mismatch"), ("not-a-uri", "invalid_store_uri")],
)
def test_server_routing_reason_survives_stdio(store: str, reason: str) -> None:
    """A rejected address retains its reason while the process remains usable."""
    command = (sys.executable, str(Path(__file__).parents[1] / "fixtures/read_only_backend.py"))
    session = StdioSession(StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=command))
    try:
        with pytest.raises(OperationError) as error:
            session.request("stores/resolve", {"store_uri": store})
        assert error.value.code == "InvalidParameter"
        assert error.value.rpc_code == INVALID_PARAMS
        assert error.value.reason == reason
        assert error.value.details.resource.kind == "store"
        assert not error.value.retryable
        result = session.request("stores/resolve", {"store_uri": "csp+demo://example/store"})
        assert "metadata" in result["store"]
    finally:
        session.close()


@pytest.mark.parametrize("command", [(), ("",), ("bad\0command",), ["python"]])
def test_registration_rejects_invalid_argv(command: tuple[str, ...]) -> None:
    """A trusted registration still needs a well-formed immutable argv sequence."""
    with pytest.raises(ValueError, match="command"):
        StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=command)


def test_unicode_request_fits_utf8_frame(tmp_path: Path) -> None:
    """Send bounded Unicode text as exact UTF-8 with only the framing newline unescaped."""
    responses = tmp_path / "responses.json"
    responses.write_text('{"crafts/publish": {}}')
    session = StdioSession(registration(tmp_path, f"fixture:{responses}"))
    session.narrow_limits(replace(LOCAL_LIMITS, max_message_bytes=1024))
    text = "😀" * 128 + "\n雪"
    capture = Mock()
    try:
        raw = session.request_raw("crafts/publish", {"text": text}, on_sent=capture)
        assert json.loads(raw)["result"] == {}
        sent = capture.call_args.args[0]
        assert text.encode("utf-8").split(b"\n")[0] in sent
        assert json.loads(sent)["params"] == {"text": text}
        assert sent.endswith(b"\n")
        assert sent.count(b"\n") == 1
        assert len(sent) <= session.limits.max_message_bytes
    finally:
        session.close()


def test_escaped_surrogate_request_preserves_session(tmp_path: Path) -> None:
    """Keep lone surrogates escaped without preventing subsequent calls."""
    session = StdioSession(registration(tmp_path, "normal"))
    params = {"text": "before-\ud800-\udfff-after"}
    try:
        assert session.request("echo", params) == params
        assert session.request("echo", {}) == {}
    finally:
        session.close()


@pytest.mark.parametrize("content", ["x" * 2048, "😀" * 300], ids=["ascii", "unicode"])
def test_request_size_limit_does_not_send_or_poison_session(tmp_path: Path, content: str) -> None:
    """A locally rejected oversized request leaves the connection usable."""
    session = StdioSession(registration(tmp_path, "normal"))
    session.narrow_limits(replace(LOCAL_LIMITS, max_message_bytes=1024))
    try:
        with pytest.raises(OperationError) as error:
            session.request("oversized", {"content": content})
        assert error.value.code == "InvalidParameter"
        assert not error.value.retryable
        assert session.request("echo", {}) == {}
    finally:
        session.close()
    assert (tmp_path / "requests").read_text() == "echo\n"


def test_batch_limit_does_not_send_or_poison_session(tmp_path: Path) -> None:
    """A rejected local batch sends no calls and leaves the peer usable."""
    session = StdioSession(registration(tmp_path, "normal"))
    try:
        with pytest.raises(OperationError) as error:
            session.request_batch("crafts/fetch", [{}] * (LOCAL_LIMITS.max_batch_items + 1))
        assert error.value.code == "InvalidParameter"
        assert session.request("echo", {}) == {}
    finally:
        session.close()
    assert (tmp_path / "requests").read_text() == "echo\n"


def test_blocked_pipe_write_obeys_deadline(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """A backend that never reads stdin cannot trap the caller in a full pipe write."""
    session = StdioSession(registration(tmp_path, "unread"), timeout=1.0)
    assert_peer_started(tmp_path, children)
    with pytest.raises(OperationError) as error:
        session.request("crafts/publish", {"content": "x" * (2 * 1024 * 1024)})
    assert error.value.code == "TransportError"
    assert error.value.retryable
    assert not (tmp_path / "requests").exists()
    assert_reaped(tmp_path, children)


def test_application_exception_reaps_backend(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """Application failures still leave the context-managed process stopped and reaped."""
    with (
        pytest.raises(ValueError, match="application failure"),
        connect_stdio({"demo": registration(tmp_path, "normal")}, MemoryIndexState()),
    ):
        raise ValueError("application failure")
    assert_reaped(tmp_path, children)


def test_crlf_response_is_valid_single_line_json(tmp_path: Path) -> None:
    """Accept a Windows text writer's terminal CRLF without accepting multiple frames."""
    session = StdioSession(registration(tmp_path, "crlf"))
    try:
        assert session.request("echo", {}) == {}
    finally:
        session.close()


def test_capture_is_not_called_for_a_request_rejected_before_write(tmp_path: Path) -> None:
    """Rejected requests produce no sent-request capture."""
    session = StdioSession(registration(tmp_path, "normal"))
    capture = Mock()
    session.narrow_limits(replace(LOCAL_LIMITS, max_message_bytes=1))
    try:
        with pytest.raises(OperationError) as failure:
            session.request_raw("echo", {}, on_sent=capture)
        assert not failure.value.retryable
        assert failure.value.message.startswith("Request has ")
        assert failure.value.message.endswith(" bytes. The maximum is 1.")
        capture.assert_not_called()
    finally:
        session.close()


def test_capture_failure_after_write_is_retryable(tmp_path: Path) -> None:
    """An observer failure after submission leaves the change unknown, so it is retryable."""
    session = StdioSession(registration(tmp_path, "normal"))
    capture = Mock(side_effect=RuntimeError("observer failed"))
    try:
        with pytest.raises(OperationError) as failure:
            session.request_raw("crafts/publish", {}, on_sent=capture)
        assert failure.value.code == "TransportError"
        assert failure.value.retryable
        capture.assert_called_once()
        with pytest.raises(OperationError, match="closed"):
            session.request_raw("crafts/publish", {})
    finally:
        session.close()
