"""GitHub failures map to portable codes and carry GitHub detail without upstream text."""

import json
import subprocess
from datetime import UTC, datetime

import pytest
from csp_sdk.errors import BackendDetail, OperationError, describe
from helpers import STORE

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.api import GhApi, GitHubApi, RefUpdateRejectedError
from csp_backend_github.errors import http_status
from csp_backend_github.repository import Repository

PRIVATE = "private-upstream-text"
SENT = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)


def _failing(monkeypatch: pytest.MonkeyPatch, stderr: str, *, returncode: int = 1, stdout: bytes = b"") -> GhApi:
    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, returncode, stdout, f"gh: {stderr} {PRIVATE}".encode())

    monkeypatch.setattr(subprocess, "run", run)
    return GhApi("github.com", "/trusted/gh", {})


def _rejected(api: GitHubApi, method: str = "GET") -> OperationError:
    with pytest.raises(OperationError) as error:
        api.request("repos/alice/store", method)
    assert PRIVATE not in describe(error.value)
    assert PRIVATE not in str(error.value.public_data())
    return error.value


def _included(status: str, *headers: str, body: bytes = b'{"message":"private-upstream-text"}') -> bytes:
    return f"HTTP/2.0 {status}\n".encode() + "".join(f"{header}\r\n" for header in headers).encode() + b"\r\n" + body


@pytest.mark.parametrize(
    ("stderr", "method", "expected"),
    [
        ("Bad credentials (HTTP 401)", "GET", ("Unauthenticated", "credential_rejected", 401)),
        ("Bad credentials (HTTP 401)", "PATCH", ("Unauthenticated", "credential_rejected", 401)),
        ("API rate limit exceeded for user ID 1. (HTTP 403)", "GET", ("Unavailable", "rate_limited", 403)),
        ("You have exceeded a secondary rate limit (HTTP 429)", "PATCH", ("Unavailable", "rate_limited", 429)),
        (
            "Resource protected by organization SAML enforcement. (HTTP 403)",
            "GET",
            ("PermissionDenied", "sso_authorization_required", 403),
        ),
        (
            "Resource not accessible by personal access token (HTTP 403)",
            "GET",
            ("PermissionDenied", "insufficient_scope", 403),
        ),
        ("Must have admin rights to Repository. (HTTP 403)", "GET", ("PermissionDenied", "http_error", 403)),
        ("Must have admin rights to Repository. (HTTP 403)", "PATCH", ("PermissionDenied", "http_error", 403)),
        ("Server Error (HTTP 502)", "GET", ("Unavailable", "http_error", 502)),
        ("Server Error (HTTP 502)", "POST", ("Unavailable", "http_error", 502)),
        ("Server Error (HTTP 502)", "PATCH", ("Unavailable", "http_error", 502)),
        (
            "Bad credentials after an upstream HTTP 500 (HTTP 401)",
            "GET",
            ("Unauthenticated", "credential_rejected", 401),
        ),
    ],
)
def test_failures_carry_github_reason_and_status_only(
    monkeypatch: pytest.MonkeyPatch, stderr: str, method: str, expected: tuple[str, str, int]
) -> None:
    """The client learns what GitHub reported and what to do next, never the raw message.

    A refusal is final. A failure GitHub did not confirm is retryable for reads and writes alike.
    """
    code, reason, status = expected
    error = _rejected(_failing(monkeypatch, stderr), method)
    assert error.code == code
    assert error.backend == BackendDetail(namespace="github", reason=reason, metadata={"httpStatus": status})
    assert error.retryable == (code == "Unavailable")


@pytest.mark.parametrize(
    ("stderr", "status"),
    [
        ("gh: Validation Failed: upstream HTTP 500 (HTTP 422)", 422),
        ("gh: message (HTTP 500) quoted (HTTP 403)", 403),
        ("gh: HTTP 502 Bad Gateway", 502),
        ("gh: request reported HTTP 500 then HTTP 503", 503),
        ("gh: tls: handshake failure", None),
    ],
)
def test_status_is_the_one_gh_appends(stderr: str, status: int | None) -> None:
    """The gh executable appends the status after the upstream message, which may quote another."""
    assert http_status(stderr) == status


@pytest.mark.parametrize(
    "stderr", ["dial tcp: lookup api.github.com: no such host", "tls: failed to verify certificate", "exit status 2"]
)
def test_failures_without_status_report_request_failure(monkeypatch: pytest.MonkeyPatch, stderr: str) -> None:
    """A gh failure that names no HTTP status is a failed request, not an HTTP error."""
    api = _failing(monkeypatch, stderr)
    for method in ("GET", "PATCH"):
        error = _rejected(api, method)
        assert error.code == "Unavailable"
        assert error.retryable
        assert error.backend == BackendDetail(namespace="github", reason="request_failed")


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH"])
def test_missing_login_never_sends_the_request(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """Exit status 4 means gh found no credential and sent nothing."""
    api = _failing(monkeypatch, "To get started with GitHub CLI, please run:  gh auth login", returncode=4)
    error = _rejected(api, method)
    assert error.code == "Unauthenticated"
    assert error.backend == BackendDetail(namespace="github", reason="credential_unavailable")
    assert not error.retryable


def test_absent_resource_stays_portable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 404 needs no GitHub detail to be actionable."""
    error = _rejected(_failing(monkeypatch, "Not Found (HTTP 404)"))
    assert error.code == "NotFound"
    assert error.backend is None
    assert not error.retryable


@pytest.mark.parametrize("status", [409, 422])
def test_rejected_branch_update_remains_internal(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """A rejected compare-and-swap is retried by the transaction, not reported."""
    with pytest.raises(RefUpdateRejectedError):
        _failing(monkeypatch, f"Update is not a fast forward (HTTP {status})").request("repos/a/b/git/refs", "PATCH")


def test_unreachable_executable_reports_request_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gh process that never answered is retryable for reads and writes."""

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(subprocess, "run", run)
    api = GhApi("github.com", "/trusted/gh", {})
    for method in ("GET", "PATCH"):
        error = _rejected(api, method)
        assert error.code == "Unavailable"
        assert error.retryable
        assert error.backend == BackendDetail(namespace="github", reason="request_failed")


@pytest.mark.parametrize(
    "stdout",
    [
        _included("200 OK", "Content-Type: application/json", "X-Ratelimit-Remaining: 4999", body=b'{"ok":true}'),
        b'HTTP/1.1 200 OK\nContent-Type: application/json\n\n{"ok":true}',
        b'HTTP/2.0 200 OK\n\r\n{"ok":true}',
        b'{"ok":true}',
    ],
)
def test_included_headers_are_split_from_the_body(monkeypatch: pytest.MonkeyPatch, stdout: bytes) -> None:
    """Responses parse the same with or without the status line and headers."""
    monkeypatch.setattr(subprocess, "run", lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, stdout, b""))
    assert GhApi("github.com", "/trusted/gh", {}).request("repos/alice/store") == {"ok": True}


def test_query_failure_is_read_after_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Typed GraphQL errors survive the included headers."""
    response = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]}
    stdout = _included("200 OK", "Content-Type: application/json", body=json.dumps(response).encode())
    api = _failing(monkeypatch, "Could not resolve to a Repository", stdout=stdout)
    assert api.request("graphql", "POST", {"query": "query { viewer { login } }"}) == response


@pytest.mark.parametrize(
    ("stderr", "headers", "retry_after"),
    [
        ("You have exceeded a secondary rate limit (HTTP 429)", ("Retry-After: 42",), 42),
        ("You have exceeded a secondary rate limit (HTTP 403)", ("retry-after: 60", "X-RateLimit-Remaining: 0"), 60),
        (
            "API rate limit exceeded for user ID 1. (HTTP 403)",
            (
                "Date: Mon, 02 Nov 2026 10:00:00 GMT",
                "X-RateLimit-Remaining: 0",
                f"X-RateLimit-Reset: {int(SENT.timestamp()) + 90}",
            ),
            90,
        ),
        (
            "API rate limit exceeded for user ID 1. (HTTP 403)",
            (f"X-RateLimit-Reset: {int(SENT.timestamp()) + 90}", "X-RateLimit-Remaining: 0"),
            None,
        ),
        (
            "You have exceeded a secondary rate limit (HTTP 429)",
            (
                "Date: Mon, 02 Nov 2026 10:00:00 GMT",
                "X-RateLimit-Remaining: 12",
                f"X-RateLimit-Reset: {int(SENT.timestamp()) + 90}",
            ),
            None,
        ),
        ("You have exceeded a secondary rate limit (HTTP 429)", ("Retry-After: Wed, 21 Oct 2015 07:28:00 GMT",), None),
    ],
)
def test_rate_limit_reports_github_wait(
    monkeypatch: pytest.MonkeyPatch, stderr: str, headers: tuple[str, ...], retry_after: int | None
) -> None:
    """The wait comes from GitHub's headers and the response date, never the local clock."""
    error = _rejected(_failing(monkeypatch, stderr, stdout=_included(str(http_status(stderr)), *headers)))
    assert error.code == "Unavailable"
    assert error.backend is not None
    assert error.backend.reason == "rate_limited"
    assert error.retry_after == retry_after


def test_rate_limit_without_headers_has_no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Output without a status line still classifies the failure and omits the wait."""
    error = _rejected(_failing(monkeypatch, "You have exceeded a secondary rate limit (HTTP 429)", stdout=b"{}"))
    assert error.code == "Unavailable"
    assert error.retry_after is None
    assert "retry_after" not in error.public_data()


class _QueryErrors(GitHubApi):
    def __init__(self, *errors: dict) -> None:
        self.errors = list(errors)

    def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        assert (endpoint, method) == ("graphql", "POST")
        assert body is not None
        return {"data": {"viewer": {"login": "alice"}, "repository": None}, "errors": self.errors}


@pytest.mark.parametrize(
    ("errors", "code", "reason"),
    [
        ([{"type": "NOT_FOUND"}], "NotFound", None),
        ([{"type": "RATE_LIMITED", "message": PRIVATE}], "Unavailable", "rate_limited"),
        (
            [{"type": "FORBIDDEN", "message": f"API rate limit exceeded {PRIVATE}"}],
            "Unavailable",
            "rate_limited",
        ),
        (
            [{"type": "FORBIDDEN", "message": f"Resource protected by organization SAML enforcement. {PRIVATE}"}],
            "NotFound",
            None,
        ),
        (
            [
                {"type": "NOT_FOUND"},
                {"type": "FORBIDDEN", "message": f"Resource not accessible by integration {PRIVATE}"},
            ],
            "NotFound",
            None,
        ),
        ([{"type": "INSUFFICIENT_SCOPES", "message": PRIVATE}], "NotFound", None),
        ([{"type": "FORBIDDEN", "message": PRIVATE}], "NotFound", None),
        ([{"type": "FORBIDDEN"}], "NotFound", None),
    ],
)
def test_query_errors_hide_private_repositories(errors: list[dict], code: str, reason: str | None) -> None:
    """A refusal before read access is established discloses neither existence nor the host's refusal."""
    with pytest.raises(OperationError) as failure:
        Repository(_QueryErrors(*errors), GitHubAddressing("github.com")).snapshot(STORE)
    error = failure.value
    assert error.code == code
    if code == "NotFound":
        assert error.message == "repository is unavailable"
        assert error.public_data() == {"resource": {"kind": "store"}}
    assert error.backend == (BackendDetail(namespace="github", reason=reason) if reason is not None else None)
    assert PRIVATE not in describe(error)
    assert PRIVATE not in str(error.public_data())


@pytest.mark.parametrize(
    ("errors", "reason"),
    [
        (
            [{"type": "FORBIDDEN", "message": f"Resource protected by organization SAML enforcement. {PRIVATE}"}],
            "sso_authorization_required",
        ),
        ([{"type": "INSUFFICIENT_SCOPES", "message": PRIVATE}], "insufficient_scope"),
        ([{"type": "FORBIDDEN", "message": PRIVATE}], None),
    ],
)
@pytest.mark.parametrize("access", ["readable", "established"])
def test_query_errors_keep_permission_after_read_access(errors: list[dict], reason: str | None, access: str) -> None:
    """Permission errors remain once the response shows read access or the caller holds a snapshot."""
    response = {"data": {"repository": {"viewerPermission": "READ"}}, "errors": errors}
    with pytest.raises(OperationError) as failure:
        Repository._check_query_errors(  # noqa: SLF001
            response if access == "readable" else {"errors": errors}, established=access == "established"
        )
    assert failure.value.code == "PermissionDenied"
    assert failure.value.backend == (BackendDetail(namespace="github", reason=reason) if reason is not None else None)
    assert PRIVATE not in describe(failure.value)


def test_graphql_rate_limit_reports_github_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A GraphQL rate limit keeps the wait GitHub sent with it."""
    headers = ("Date: Mon, 02 Nov 2026 10:00:00 GMT", "X-RateLimit-Remaining: 0")
    reset = f"X-RateLimit-Reset: {int(SENT.timestamp()) + 30}"
    body = json.dumps({"data": None, "errors": [{"type": "RATE_LIMITED", "message": PRIVATE}]}).encode()
    api = _failing(monkeypatch, "API rate limit exceeded", stdout=_included("200 OK", *headers, reset, body=body))
    with pytest.raises(OperationError) as failure:
        api.request("graphql", "POST", {"query": "query { viewer { login } }"})
    assert (failure.value.code, failure.value.retry_after) == ("Unavailable", 30)
    assert failure.value.backend == BackendDetail(
        namespace="github", reason="rate_limited", metadata={"httpStatus": 200}
    )


def test_untyped_graphql_errors_are_http_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway timeout body has no GraphQL type, so it keeps its HTTP status."""
    body = json.dumps({"data": None, "errors": [{"message": PRIVATE}]}).encode()
    api = _failing(monkeypatch, "Something went wrong", stdout=_included("502 Bad Gateway", body=body))
    with pytest.raises(OperationError) as failure:
        api.request("graphql", "POST", {"query": "query { viewer { login } }"})
    assert failure.value.code == "Unavailable"
    assert failure.value.backend == BackendDetail(namespace="github", reason="http_error", metadata={"httpStatus": 502})


@pytest.mark.parametrize(("method", "code"), [("GET", "Unauthenticated"), ("PATCH", "Unauthenticated")])
def test_status_line_is_authoritative_when_gh_omits_it(monkeypatch: pytest.MonkeyPatch, method: str, code: str) -> None:
    """Gh only appends a status when the body has a message, so the response line decides."""
    api = _failing(monkeypatch, "invalid character 'x' looking for value", stdout=_included("401 Unauthorized"))
    error = _rejected(api, method)
    assert error.code == code
    assert error.backend == BackendDetail(
        namespace="github", reason="credential_rejected", metadata={"httpStatus": 401}
    )
    assert not error.retryable


def test_implausible_wait_headers_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A header too long to be a delay never raises; the failure keeps its classification."""
    stdout = _included("429 Too Many Requests", "Retry-After: " + "9" * 5000)
    error = _rejected(_failing(monkeypatch, "You have exceeded a secondary rate limit (HTTP 429)", stdout=stdout))
    assert (error.code, error.retry_after) == ("Unavailable", None)


def test_invalid_read_response_can_be_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed response is not stored data; a read reports it as unavailable."""
    monkeypatch.setattr(subprocess, "run", lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, b"{", b""))
    with pytest.raises(OperationError) as failure:
        GhApi("github.com", "/trusted/gh", {}).request("repos/alice/store")
    assert failure.value.code == "Unavailable"
    assert failure.value.backend == BackendDetail(namespace="github", reason="invalid_response")


def test_terminal_settings_never_reach_gh() -> None:
    """Forced colour or a pager would decorate the headers and body gh prints."""
    api = GhApi(
        "github.com", "/trusted/gh", {"CLICOLOR_FORCE": "1", "GH_FORCE_TTY": "1", "GH_PAGER": "less", "PATH": "/bin"}
    )
    assert api.environment == {"PATH": "/bin", "GH_PROMPT_DISABLED": "1"}
