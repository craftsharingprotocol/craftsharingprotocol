"""Pooled HTTP transport, saved authentication, and mutation outcome boundaries."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread, local

import httpx
import pytest
from csp_sdk.errors import BackendDetail, OperationError
from helpers import URI, revision_files, seed

from csp_backend_github.api import GhApi, HttpApi, RefUpdateRejectedError
from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub

pytestmark = pytest.mark.usefixtures("saved_auth")


@pytest.fixture
def saved_auth(monkeypatch: pytest.MonkeyPatch) -> list:
    """Capture auth lookups while keeping fixture credentials out of command arguments."""
    calls = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[1:3] == ["config", "get"]:
            return subprocess.CompletedProcess(args, 0, b"alice", b"")
        calls.append((args, kwargs))
        assert args[1:3] == ["auth", "token"]
        return subprocess.CompletedProcess(args, 0, b"saved-example-credential", b"")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize(
    ("host", "rest", "graphql"),
    [
        ("github.com", "https://api.github.com/", "https://api.github.com/graphql"),
        ("team.ghe.com", "https://api.team.ghe.com/", "https://api.team.ghe.com/graphql"),
        ("code.example.com", "https://code.example.com/api/v3/", "https://code.example.com/api/graphql"),
    ],
)
def test_http_host_binding(saved_auth: list, host: str, rest: str, graphql: str) -> None:
    """Each configured host supplies its own saved credential and API roots."""
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer saved-example-credential"
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = HttpApi(host, "/trusted/gh", {"GH_TOKEN": "ambient-example-credential"}, client)
        with api.write_scope(), api.write_scope():
            api.request("user")
            api.request("graphql", "POST", {"query": "query { viewer { login } }"})
        assert [str(request.url) for request in requests] == [rest + "user", graphql]
        assert "authorization" not in client.headers
    assert len(saved_auth) == 1
    assert saved_auth[0][0] == ["/trusted/gh", "auth", "token", "--hostname", host, "--user", "alice"]
    assert "GH_TOKEN" not in saved_auth[0][1]["env"]


def test_named_account_does_not_fall_back_to_active_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing saved account stops before sending an HTTP request."""

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert args == ["/trusted/gh", "auth", "token", "--hostname", "github.com", "--user", "alice-work"]
        return subprocess.CompletedProcess(args, 1, b"", b"private diagnostic")

    def handle(_request: httpx.Request) -> httpx.Response:
        pytest.fail("request used another account")

    monkeypatch.setattr(subprocess, "run", run)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = HttpApi("github.com", "/trusted/gh", {}, client, user="alice-work")
        with pytest.raises(OperationError) as exc:
            api.request("user")
    assert exc.value.code == "Unauthenticated"


@pytest.mark.parametrize(
    ("endpoint", "matches"),
    [
        ("search/code?q=%22API%22%20in%3Afile%20filename%3Acsp_store.json", True),
        ("search/code?q=filename%3Acsp_store.json", False),
        ("search/code?q=%22in%3Afile%22%20filename%3Acsp_store.json", False),
        ("user", False),
    ],
)
@pytest.mark.parametrize("host", ["github.com", "code.example.com"])
def test_search_excerpts_use_native_media_type_in_both_transports(
    monkeypatch: pytest.MonkeyPatch, endpoint: str, *, matches: bool, host: str
) -> None:
    """Only text queries request excerpts, for pooled HTTP and gh fallback."""
    requests = []
    commands = []
    run = subprocess.run

    def capture(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[1] == "api":
            commands.append(args)
            return subprocess.CompletedProcess(args, 0, b"{}", b"")
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", capture)

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "total_count": 0})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = HttpApi(host, "/trusted/gh", {}, client)
        api.request(endpoint)
    GhApi(host, "/trusted/gh", {}).request(endpoint)
    assert ("Accept: application/vnd.github.text-match+json" in commands[0]) is matches
    assert (requests[0].headers["Accept"] == "application/vnd.github.text-match+json") is matches


def test_request_with_headers_reports_enterprise_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both transports surface the GHES version header from the repository read-back."""
    run = subprocess.run

    def capture(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[1] == "api":
            return subprocess.CompletedProcess(
                args, 0, b"HTTP/2 200\r\nX-GitHub-Enterprise-Version: 3.20.9\r\n\r\n{}", b""
            )
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", capture)
    body, headers = GhApi("code.example.com", "/trusted/gh", {}).request_with_headers("repos/alice/store")
    assert body == {}
    assert headers["x-github-enterprise-version"] == "3.20.9"

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={}, headers={"X-GitHub-Enterprise-Version": "3.20.9"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        body, headers = HttpApi("code.example.com", "/trusted/gh", {}, client).request_with_headers("repos/alice/store")
    assert body == {}
    assert headers["x-github-enterprise-version"] == "3.20.9"


@pytest.mark.parametrize("endpoint", ["/user", "--help", "https://other.example/user"])
def test_invalid_endpoint_precedes_auth(saved_auth: list, endpoint: str) -> None:
    """Invalid addresses cannot trigger credential capture or an outbound request."""
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as client,
        pytest.raises(OperationError) as error,
    ):
        HttpApi("github.com", "/trusted/gh", {}, client).request(endpoint)
    assert error.value.code == "InvalidParameter"
    assert saved_auth == []


@pytest.mark.parametrize("mutation", [False, True])
@pytest.mark.parametrize("failure", ["timeout", "bad-json", "oversized", "redirect", "http500"])
def test_http_failure_outcomes(monkeypatch: pytest.MonkeyPatch, *, mutation: bool, failure: str) -> None:
    """Possible commits are retryable but never cause automatic transport retries."""
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private diagnostic saved-example-credential", request=request)
        if failure == "oversized":
            return httpx.Response(200, content=b"x" * 33)
        if failure == "redirect":
            return httpx.Response(302, headers={"Location": "https://other.example/"})
        if failure == "http500":
            return httpx.Response(500, json={"message": "private diagnostic"})
        return httpx.Response(200, content=b"{")

    monkeypatch.setattr("csp_backend_github.api.RESPONSE_LIMIT", 32)
    with httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        api = HttpApi("github.com", "/trusted/gh", {}, client)
        with pytest.raises(OperationError) as error:
            api.request("graphql", "POST", {"query": "mutation { commit }" if mutation else "query { viewer }"})
    expected = "InvalidStoredData" if failure == "oversized" and not mutation else "Unavailable"
    assert error.value.code == expected
    assert error.value.retryable == (expected == "Unavailable")
    assert "private diagnostic" not in str(error.value)
    assert "saved-example-credential" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(("status", "code"), [(401, "Unauthenticated"), (403, "PermissionDenied"), (404, "NotFound")])
def test_http_confirmed_denials(status: int, code: str) -> None:
    """A confirmed denial is distinct from an unconfirmed mutating response."""
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, json={}))) as client,
        pytest.raises(OperationError) as error,
    ):
        HttpApi("github.com", "/trusted/gh", {}, client).request("graphql", "POST", {"query": "mutation { x }"})
    assert error.value.code == code
    assert not error.value.retryable


@pytest.mark.parametrize(
    ("response", "code", "reason", "retry_after"),
    [
        (
            httpx.Response(429, headers={"Retry-After": "42"}, json={"message": "slow down"}),
            "Unavailable",
            "rate_limited",
            42,
        ),
        (
            httpx.Response(403, json={"message": "Resource protected by organization SAML enforcement."}),
            "PermissionDenied",
            "sso_authorization_required",
            None,
        ),
        (httpx.Response(401, json={"message": "Bad credentials"}), "Unauthenticated", "credential_rejected", None),
    ],
)
def test_http_failures_carry_github_detail(
    response: httpx.Response, code: str, reason: str, retry_after: int | None
) -> None:
    """The HTTPS transport reports the same GitHub reasons, status, and wait as gh."""
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: response)) as client,
        pytest.raises(OperationError) as error,
    ):
        HttpApi("github.com", "/trusted/gh", {}, client).request("repos/alice/store")
    assert (error.value.code, error.value.retry_after) == (code, retry_after)
    assert error.value.retryable == (code == "Unavailable")
    assert error.value.backend == BackendDetail(
        namespace="github", reason=reason, metadata={"httpStatus": response.status_code}
    )
    assert "SAML" not in str(error.value.public_data())


def test_http_graphql_rate_limit_keeps_the_wait_and_rejects_the_write() -> None:
    """A rate-limited GraphQL write is retryable after GitHub's wait."""
    body = {"data": None, "errors": [{"type": "RATE_LIMITED", "message": "private"}]}
    headers = {"Date": "Mon, 02 Nov 2026 10:00:00 GMT", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1793613630"}
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, json=body))
        ) as client,
        pytest.raises(OperationError) as error,
    ):
        HttpApi("github.com", "/trusted/gh", {}, client).request("graphql", "POST", {"query": "mutation { x }"})
    assert (error.value.code, error.value.retry_after, error.value.retryable) == ("Unavailable", 30, True)


def test_http_contents_projection_and_graphql_errors() -> None:
    """Contents lookups retain bounded location metadata; GraphQL errors reach their owner."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/graphql":
            return httpx.Response(200, json={"data": None, "errors": [{"type": "STALE_DATA"}]})
        assert request.headers["Accept"] == "application/vnd.github.object+json"
        return httpx.Response(
            200, json={"type": "file", "sha": "pinned", "size": 1, "download_url": None, "content": "private payload"}
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = HttpApi("github.com", "/trusted/gh", {}, client)
        assert api.request("repos/a/b/contents/file?ref=pinned") == {
            "type": "file",
            "sha": "pinned",
            "size": 1,
            "download_url": None,
        }
        assert api.request("graphql", "POST", {"query": "mutation { x }"})["errors"] == [{"type": "STALE_DATA"}]


def test_http_patch_conflict() -> None:
    """REST ref rejection retains the conditional writer's contention signal."""
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(422, json={}))) as client,
        pytest.raises(RefUpdateRejectedError),
    ):
        HttpApi("github.com", "/trusted/gh", {}, client).request("repos/a/b/git/refs/heads/main", "PATCH")


def test_factory_uses_and_closes_owned_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production composition performs publication through HTTP and closes its pool."""
    fixture = FakeGitHub()
    seed(fixture)
    clients = []
    real_client = httpx.Client

    def handle(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.raw_path.decode().lstrip("/")
        if request.headers["Accept"] == "application/vnd.github.raw+json":
            return httpx.Response(200, content=fixture.blobs[endpoint.rsplit("/", 1)[-1]])
        data = json.loads(request.content) if request.content else None
        return httpx.Response(200, json=fixture.request(endpoint, request.method, data))

    def client_factory(**kwargs: object) -> httpx.Client:
        client = real_client(transport=httpx.MockTransport(handle), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("csp_backend_github.factory.shutil.which", lambda _: "/trusted/gh")
    monkeypatch.setattr("csp_backend_github.factory.httpx.Client", client_factory)
    with BackendFactory() as factory:
        backend = factory.github(cache_enabled=False)
        first = backend.operations.publish(URI, revision_files())
        assert backend.operations.fetch(URI).index == first.index
        assert factory.github(cache_enabled=False) is backend
        assert len(clients) == 1
        assert not clients[0].is_closed
    assert clients[0].is_closed


def test_http_reuses_real_connection() -> None:
    """Two requests use the same TCP connection with an HTTP/1.1 server."""
    peers = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            peers.append(self.client_address)
            body = b'{"login":"alice"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(trust_env=False) as client:
            api = HttpApi("github.com", "/trusted/gh", {}, client)
            api.rest_url = f"http://127.0.0.1:{server.server_port}/"
            with api.write_scope():
                assert api.request("user") == api.request("user") == {"login": "alice"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    expected_requests = 2
    assert len(peers) == expected_requests
    assert peers[0] == peers[1]


def test_parallel_write_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Concurrent writes retain independent captured credentials and release them afterward."""
    barrier, caller = Barrier(2), local()

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, 0, caller.saved.encode(), b"")

    def handle(request: httpx.Request) -> httpx.Response:
        barrier.wait(timeout=5)
        assert request.headers["Authorization"] == "Bearer " + caller.initial
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(subprocess, "run", run)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = HttpApi("github.com", "/trusted/gh", {}, client)

        def write(credential: str) -> None:
            caller.saved = caller.initial = credential
            with api.write_scope(), api.write_scope():
                caller.saved = "changed-example-credential"
                assert api.request("graphql", "POST", {"query": "mutation { x }"}) == {"ok": True}
            assert api.credential_key() is None

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(write, ["first-example-credential", "second-example-credential"]))
