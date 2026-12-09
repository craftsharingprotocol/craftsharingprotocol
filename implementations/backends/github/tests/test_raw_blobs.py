"""Raw Git blob transport bounds, authentication and immutable object verification."""

import base64
import hashlib
import subprocess
import tempfile
from pathlib import Path

import httpx
import pytest
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from helpers import STORE, seed, store_tree

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.api import GhApi, HttpApi
from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import Repository
from csp_backend_github.testing.fake_github import FakeGitHub

ENDPOINT = "repos/alice/store/git/blobs/" + "a" * 40
SAVED_CREDENTIAL = "saved-example-credential"
STATUS = b"HTTP/2.0 200 OK\r\nContent-Type: application/vnd.github.raw+json\r\n\r\n"


@pytest.mark.parametrize("transport", ["json", "raw", "http"])
@pytest.mark.parametrize("maximum", [-1, -2])
def test_negative_blob_bound_is_rejected_before_io(
    monkeypatch: pytest.MonkeyPatch, transport: str, maximum: int
) -> None:
    """Invalid bounds cannot invoke a transport or become an unbounded read."""

    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("invalid blob bound reached the transport")

    client = httpx.Client(transport=httpx.MockTransport(unexpected))
    api = {
        "json": FakeGitHub(),
        "raw": GhApi("github.com", "/trusted/gh", {}),
        "http": HttpApi("github.com", "/trusted/gh", {}, client),
    }[transport]

    monkeypatch.setattr(api, "request", unexpected)
    monkeypatch.setattr(subprocess, "run", unexpected)
    with pytest.raises(ValueError, match="Git blob limit must be nonnegative"):
        api.read_blob(ENDPOINT, maximum)


@pytest.mark.parametrize("content", [b"", bytes(range(256)), "Craft café".encode()])
def test_json_transport_fallback_preserves_blob_bytes(content: bytes) -> None:
    """Injected transports implementing only request retain binary support."""
    api = FakeGitHub()
    api.seed("alice/store", {"payload": content})
    identity = next(iter(api.blobs))
    assert api.read_blob(f"repos/alice/store/git/blobs/{identity}", len(content)) == content
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    "blob",
    [
        {},
        {"encoding": "utf8", "size": 3, "content": "YWJj"},
        {"encoding": "base64", "size": True, "content": "YQ=="},
        {"encoding": "base64", "size": -1, "content": ""},
        {"encoding": "base64", "size": 4, "content": "YWJjZA=="},
        {"encoding": "base64", "size": 3, "content": None},
        {"encoding": "base64", "size": 3, "content": "!bad"},
        {"encoding": "base64", "size": 3, "content": "YQ=="},
        {"encoding": "base64", "size": 3, "content": "YWJjZGVm"},
    ],
)
def test_json_transport_rejects_malformed_or_oversized_blob(monkeypatch: pytest.MonkeyPatch, blob: dict) -> None:
    """Invalid injected representations fail with the backend error contract."""
    api = FakeGitHub()
    monkeypatch.setattr(api, "request", lambda _endpoint: blob)
    with pytest.raises(OperationError) as error:
        api.read_blob(ENDPOINT, 3)
    assert error.value.code == "InvalidStoredData"


def test_json_transport_accepts_wrapped_base64(monkeypatch: pytest.MonkeyPatch) -> None:
    """Line wrapping does not change blob bytes or their declared bounds."""
    content = bytes(range(256))
    blob = {"encoding": "base64", "size": len(content), "content": base64.encodebytes(content).decode()}
    api = FakeGitHub()
    monkeypatch.setattr(api, "request", lambda _endpoint: blob)
    assert api.read_blob(ENDPOINT, len(content)) == content


@pytest.mark.parametrize("content", [b"", bytes(range(256)), "Craft café".encode()])
def test_gh_raw_blob_uses_pinned_host_authentication(monkeypatch: pytest.MonkeyPatch, content: bytes) -> None:
    """Raw media uses the same registered host and pinned credential as JSON."""
    calls = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[1:3] == ["config", "get"]:
            return subprocess.CompletedProcess(args, 0, b"alice", b"")
        calls.append((args, kwargs))
        if args[1] == "auth":
            return subprocess.CompletedProcess(args, 0, b"saved-example-credential", b"")
        kwargs["stdout"].write(STATUS + content)
        return subprocess.CompletedProcess(args, 0, None, b"")

    monkeypatch.setattr(subprocess, "run", run)
    api = GhApi("enterprise.example.com", "/trusted/gh", {"GH_TOKEN": "ambient-example-credential"})
    with api.read_scope():
        assert api.read_blob(ENDPOINT, len(content)) == content

    args, kwargs = calls[1]
    assert args == [
        "/trusted/gh",
        "api",
        "--hostname",
        "enterprise.example.com",
        "--method",
        "GET",
        ENDPOINT,
        "--include",
        "--header",
        "Accept: application/vnd.github.raw+json",
    ]
    assert kwargs["env"]["GH_TOKEN"] == SAVED_CREDENTIAL
    assert kwargs["timeout"] == api.timeout
    assert kwargs["stdout"].closed


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "Unauthenticated"),
        (403, "PermissionDenied"),
        (404, "NotFound"),
        (429, "Unavailable"),
        (500, "Unavailable"),
    ],
)
def test_raw_blob_preserves_http_error_categories(monkeypatch: pytest.MonkeyPatch, status: int, code: str) -> None:
    """Host failures are classified without leaking response diagnostics."""
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, None, f"private detail HTTP {status}".encode()),
    )
    with pytest.raises(OperationError) as error:
        GhApi("github.com", "/trusted/gh", {}).read_blob(ENDPOINT, 3)
    assert error.value.code == code
    assert "private detail" not in str(error.value)


@pytest.mark.parametrize("failure", [OSError("private detail"), subprocess.TimeoutExpired("gh", 1)])
def test_raw_blob_execution_failure_closes_output(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    """Timeouts and failed process launches release temporary output files."""
    outputs = []

    def run(*_args: object, **kwargs: object) -> None:
        outputs.append(kwargs["stdout"])
        raise failure

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(OperationError) as error:
        GhApi("github.com", "/trusted/gh", {}).read_blob(ENDPOINT, 3)
    assert error.value.code == "Unavailable"
    assert outputs[0].closed


def test_raw_blob_rejects_more_than_the_requested_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raw responses cannot exceed the accepted tree entry's size."""

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        kwargs["stdout"].write(STATUS + b"four")
        return subprocess.CompletedProcess(args, 0, None, b"")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(OperationError) as error:
        GhApi("github.com", "/trusted/gh", {}).read_blob(ENDPOINT, 3)
    assert error.value.code == "InvalidStoredData"


def test_raw_blob_buffer_failure_is_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local buffering failures remain transport failures without leaking paths."""

    def unavailable() -> None:
        raise OSError("private filesystem path")

    monkeypatch.setattr(tempfile, "TemporaryFile", unavailable)
    with pytest.raises(OperationError) as error:
        GhApi("github.com", "/trusted/gh", {}).read_blob(ENDPOINT, 3)
    assert error.value.code == "Unavailable"
    assert "private filesystem path" not in str(error.value)


@pytest.mark.parametrize("content", [b"", bytes(range(256)), "Craft café".encode()])
def test_http_raw_blob_streams_bounded_bytes(monkeypatch: pytest.MonkeyPatch, content: bytes) -> None:
    """The pooled transport requests raw media with the pinned credential."""
    monkeypatch.setattr(
        subprocess, "run", lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, SAVED_CREDENTIAL.encode(), b"")
    )
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = HttpApi("github.com", "/trusted/gh", {}, client)
        with api.read_scope():
            assert api.read_blob(ENDPOINT, len(content)) == content
    assert str(requests[0].url) == "https://api.github.com/" + ENDPOINT
    assert requests[0].headers["Accept"] == "application/vnd.github.raw+json"
    assert requests[0].headers["Authorization"] == "Bearer " + SAVED_CREDENTIAL


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (200, b"four", "InvalidStoredData"),
        (401, b"", "Unauthenticated"),
        (404, b"", "NotFound"),
        (500, b"", "Unavailable"),
    ],
)
def test_http_raw_blob_bounds_and_failures(
    monkeypatch: pytest.MonkeyPatch, status: int, body: bytes, code: str
) -> None:
    """Pooled raw reads keep the tree-entry bound and the transport error contract."""
    monkeypatch.setattr(
        subprocess, "run", lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, SAVED_CREDENTIAL.encode(), b"")
    )
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, content=body))) as client:
        api = HttpApi("github.com", "/trusted/gh", {}, client)
        with pytest.raises(OperationError) as error:
            api.read_blob(ENDPOINT, 3)
    assert error.value.code == code


@pytest.mark.parametrize("fault", ["short", "same-size", "long"])
@pytest.mark.parametrize("cached", [False, True])
def test_repository_verifies_raw_bytes_before_retention(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str, *, cached: bool
) -> None:
    """A transport cannot poison memory or disk with a mismatched Git object."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory().github(apis={"github.com": api}, cache_enabled=cached, cache_dir=tmp_path)
    blob = api.read_blob
    request = api.request

    def truncated(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(endpoint, method, body)
        if endpoint == "graphql" and not (body or {}).get("query", "").startswith("query CspStoreAudience("):
            result["data"]["repository"]["defaultBranchRef"]["target"]["f0"]["object"]["isTruncated"] = True
        return result

    def corrupted(endpoint: str, maximum: int) -> bytes:
        content = blob(endpoint, maximum)
        return {"short": content[:-1], "same-size": b"x" * len(content), "long": content + b"x"}[fault]

    monkeypatch.setattr(api, "read_blob", corrupted)
    monkeypatch.setattr(api, "request", truncated)
    with pytest.raises(OperationError) as error:
        backend.operations.resolve(STORE)
    assert error.value.code == "InvalidStoredData"
    assert isinstance(error.value.__cause__, InvalidDataError)
    assert not list(tmp_path.rglob("csp_store.json"))
    monkeypatch.setattr(api, "read_blob", blob)
    assert backend.operations.resolve(STORE).store_metadata == api.files("alice/store")[".csp_store/csp_store.json"]


def test_repository_accepts_sha256_git_objects() -> None:
    """The byte transport preserves the repository's supported Git identity formats."""
    api = FakeGitHub()
    seed(api)
    path = ".csp_store/csp_store.json"
    entry = store_tree(api)[path]
    content = api.blobs[entry["sha"]]
    identity = hashlib.sha256(f"blob {len(content)}\0".encode() + content).hexdigest()
    entry["sha"] = identity
    api.blobs[identity] = content
    repository = Repository(api, GitHubAddressing("github.com"))
    assert repository.read(repository.snapshot(STORE), path, len(content)).content == content
