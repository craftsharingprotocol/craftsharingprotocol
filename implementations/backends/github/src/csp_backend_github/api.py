"""Host-scoped GitHub API adapter. Credentials never come from store content."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from threading import Lock
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import httpx
from csp_sdk.errors import (
    AlreadyExistsError,
    ErrorReason,
    InvalidParameterError,
    InvalidStoredDataError,
    InvalidSubmissionError,
    NotFoundError,
    PermissionDeniedError,
    UnauthenticatedError,
    UnavailableError,
)
from csp_sdk.model.documents import load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import matches

from csp_backend_github.errors import GitHubReason, RefUpdateRejectedError, detail, forbidden_reason, http_status
from csp_backend_github.history import publish_deletion

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from csp_sdk.model.revision import File

    from csp_backend_github.repository import Snapshot

RESPONSE_LIMIT = 64 * 1024 * 1024
# gh exits with this status when no credential is available, before sending any request.
_AUTHENTICATION_REQUIRED = 4
# Settings that make gh decorate its output for a terminal, which corrupts parsed headers and bodies.
_TERMINAL_SETTINGS = {"CLICOLOR_FORCE", "GH_FORCE_TTY", "GH_PAGER"}
_STATUS_LINE = re.compile(rb"HTTP/[0-9.]+ (\d{3})(?: |\r?$)")
# Longer values are not plausible delays or epoch seconds, and would slow int().
_MAX_DIGITS = 12
# GitHub's refusal phrases appear early in an error body; the rest is never read.
_MESSAGE_BYTES = 4096
# --include prints the status line and headers before a raw blob body.
_HEADER_BYTES = 64 * 1024


def _check_endpoint(endpoint: str) -> None:
    if endpoint.startswith(("/", "-")) or "://" in endpoint:
        raise InvalidParameterError("API endpoint must be relative to the registered host")


def _contents_request(endpoint: str, method: str) -> bool:
    return method == "GET" and re.match(r"repos/[^/]+/[^/]+/contents/", endpoint) is not None


def _text_match_request(endpoint: str, method: str) -> bool:
    return (
        method == "GET"
        and endpoint.startswith("search/code?")
        and "in:file" in parse_qs(urlsplit(endpoint).query).get("q", [""])[0].split()
    )


def _repository_creation(endpoint: str, method: str) -> bool:
    return method == "POST" and (endpoint == "user/repos" or re.fullmatch(r"orgs/[^/]+/repos", endpoint) is not None)


def _mutation(endpoint: str, method: str, body: dict | None) -> bool:
    return (
        _repository_creation(endpoint, method)
        or method == "PATCH"
        or (endpoint == "graphql" and body is not None and body.get("query", "").lstrip().startswith("mutation"))
    )


def _unconfirmed(message: str, reason: GitHubReason) -> Exception:
    """Report a request whose result is unknown; the identical request may be sent again."""
    return UnavailableError(message, backend=detail(reason))


def _decode(raw: bytes) -> dict:
    try:
        return load(raw, "GitHub API response", limit=RESPONSE_LIMIT)
    except InvalidDataError as exc:
        # A response GitHub sent is not stored data, so the request can be retried.
        raise _unconfirmed("GitHub returned an invalid API response", GitHubReason.INVALID_RESPONSE) from exc


def _rejection(
    status: int | None, message: str, headers: Mapping[str, str], *, method: str, creation: bool = False
) -> Exception:
    """Map a failed request to a portable error with GitHub detail and no upstream text.

    A refused write is final because GitHub applied nothing. A failure GitHub did not
    confirm is ``Unavailable``. ``message`` is read only for GitHub's fixed phrases.
    """
    if creation and status in {
        HTTPStatus.CONFLICT,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        HTTPStatus.BAD_REQUEST,
        HTTPStatus.NOT_FOUND,
    }:
        refusal = {HTTPStatus.CONFLICT: AlreadyExistsError, HTTPStatus.NOT_FOUND: PermissionDeniedError}.get(
            status, InvalidSubmissionError
        )
        return refusal("GitHub rejected repository creation")
    if status == HTTPStatus.NOT_FOUND:
        return NotFoundError("GitHub API request failed")
    if method == "PATCH" and status in {HTTPStatus.CONFLICT, HTTPStatus.UNPROCESSABLE_ENTITY}:
        return RefUpdateRejectedError("GitHub rejected the branch update")
    reason = _reason(status, message)
    facts = detail(reason, httpStatus=status) if status is not None else detail(reason)
    if reason == GitHubReason.RATE_LIMITED:
        return UnavailableError("GitHub API request failed", retry_after=_retry_after(headers), backend=facts)
    if status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
        refused = UnauthenticatedError if status == HTTPStatus.UNAUTHORIZED else PermissionDeniedError
        return refused("GitHub API request failed", backend=facts)
    return UnavailableError("GitHub API request failed", backend=facts)


def _reason(status: int | None, message: str) -> GitHubReason:
    if status is None:
        return GitHubReason.REQUEST_FAILED
    if status == HTTPStatus.UNAUTHORIZED:
        return GitHubReason.CREDENTIAL_REJECTED
    if status == HTTPStatus.FORBIDDEN:
        return forbidden_reason(message) or GitHubReason.HTTP_ERROR
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return GitHubReason.RATE_LIMITED
    return GitHubReason.HTTP_ERROR


def _retry_after(headers: Mapping[str, str]) -> int | None:
    """Read GitHub's wait hint from its own headers, never from the local clock."""
    if (delay := headers.get("retry-after", "")).isdecimal() and len(delay) <= _MAX_DIGITS:
        return int(delay)
    reset = headers.get("x-ratelimit-reset", "")
    if (
        headers.get("x-ratelimit-remaining") != "0"
        or not reset.isdecimal()
        or len(reset) > _MAX_DIGITS
        or "date" not in headers
    ):
        return None
    try:
        sent = parsedate_to_datetime(headers["date"])
    except (TypeError, ValueError):
        return None
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    return int(reset) - int(sent.timestamp())


def _split_response(raw: bytes) -> tuple[int | None, dict[str, str], bytes]:
    """Separate the status line and headers that --include prints from the body.

    Output without a status line is all body.
    """
    if not raw.startswith(b"HTTP/"):
        return None, {}, raw
    first = raw.split(b"\n", 1)[0]
    status = int(match[1]) if (match := _STATUS_LINE.match(first)) else None
    headers: dict[str, str] = {}
    position = len(first) + 1
    while position <= len(raw) and (end := raw.find(b"\n", position)) >= 0:
        line = raw[position:end].rstrip(b"\r")
        position = end + 1
        if not line:
            return status, headers, raw[position:]
        name, separator, value = line.decode("latin-1").partition(":")
        if separator:
            headers[name.strip().lower()] = value.strip()
    return status, headers, b""


def _query_failure(raw: bytes, status: int | None, headers: Mapping[str, str]) -> dict | None:
    """Return GraphQL execution errors for the caller to classify.

    A rate limit is classified here, where GitHub's wait hint is still known. Errors
    without a GraphQL type, such as a gateway timeout, are HTTP failures.
    """
    try:
        response = load(raw, "GitHub API response", limit=RESPONSE_LIMIT)
    except InvalidDataError:
        return None
    errors = response.get("errors")
    if not isinstance(errors, list) or not all(isinstance(error, dict) for error in errors):
        return response if errors else None
    types = {error.get("type") for error in errors}
    if "RATE_LIMITED" in types:
        facts = detail(GitHubReason.RATE_LIMITED, httpStatus=status) if status else detail(GitHubReason.RATE_LIMITED)
        raise UnavailableError(
            "GitHub API rate limit",
            retry_after=_retry_after(headers),
            backend=facts,
        )
    return response if errors and types != {None} else None


class GitHubApi(ABC):
    """Host-bound transport returning decoded GitHub API objects."""

    @abstractmethod
    def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        """Send a relative API request or raise a classified operation failure."""

    def request_with_headers(
        self, endpoint: str, method: str = "GET", body: dict | None = None
    ) -> tuple[dict, Mapping[str, str]]:
        """Send a request and return its response headers, keyed by lower-case name.

        Transports that do not surface headers return none, which fails closed
        wherever a header is required to confirm a result.
        """
        return self.request(endpoint, method, body), {}

    def read_blob(self, endpoint: str, maximum: int) -> bytes:
        """Read bounded Git blob bytes through an injected JSON transport."""
        if maximum < 0:
            raise ValueError("Git blob limit must be nonnegative")
        blob = self.request(endpoint)
        try:
            size, encoded = blob["size"], blob["content"]
            if blob.get("encoding") != "base64" or type(size) is not int or not 0 <= size <= maximum:
                raise ValueError("invalid Git blob representation")
            if not isinstance(encoded, str):
                raise TypeError("invalid Git blob content")
            encoded = "".join(encoded.splitlines())
            if len(encoded) > ((maximum + 2) // 3) * 4:
                raise ValueError("oversized Git blob content")
            content = base64.b64decode(encoded, validate=True)
            if len(content) != size:
                raise ValueError("Git blob size mismatch")
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidStoredDataError(
                "GitHub returned an invalid Git blob", backend=detail(GitHubReason.INVALID_RESPONSE)
            ) from exc
        return content

    def rewrite_history(
        self,
        _snapshot: Snapshot,
        _files: dict[str, File | None],
        _path: str,
        _message: str,
        _verify: Callable[[], None],
        /,
    ) -> None:
        """Publish a deletion with a conditional history rewrite, when supported by this transport."""
        raise UnavailableError("this GitHub transport cannot rewrite branch history")

    @contextmanager
    def read_scope(self) -> Iterator[None]:
        """Keep injected credentials stable for the duration of a read."""
        yield

    @contextmanager
    def write_scope(self) -> Iterator[None]:
        """Keep injected credentials stable until the mutation result is known."""
        yield

    def credential_key(self) -> str | None:
        """Identify pinned credentials for process-local caches, or disable reuse."""
        return None


class GhApi(GitHubApi):
    """Use a trusted gh executable with saved credentials for the registered host."""

    def __init__(  # noqa: PLR0913
        self,
        host: str,
        executable: str,
        environment: Mapping[str, str],
        timeout: float = 60,
        *,
        user: str | None = None,
        bind_account: bool = False,
    ) -> None:
        matches(host, r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", "registered host")
        self.host, self.executable, self.timeout = host, executable, timeout
        self.user = user
        self._bind_account = bind_account
        self._account_lock = Lock()
        self.environment = {
            k: v
            for k, v in environment.items()
            if k
            not in {
                "GH_TOKEN",
                "GITHUB_TOKEN",
                "GH_ENTERPRISE_TOKEN",
                "GITHUB_ENTERPRISE_TOKEN",
                "GH_HOST",
                "GH_REPO",
                "GH_DEBUG",
                "GH_CONFIG_DIR",
                *_TERMINAL_SETTINGS,
            }
        }
        self.environment["GH_PROMPT_DISABLED"] = "1"
        self._token: ContextVar[str | None] = ContextVar("github_operation_token", default=None)

    @contextmanager
    def read_scope(self) -> Iterator[None]:
        """Pin saved host credentials and reject a login change before returning."""
        if self._token.get() is not None:
            yield
            return
        saved = self._saved_token()
        token = self._token.set(saved)
        try:
            yield
            if self._saved_token() != saved:
                raise UnauthenticatedError(
                    "authenticated caller changed during read", reason=ErrorReason.AUTHENTICATION_CHANGED
                )
        finally:
            self._token.reset(token)

    def _saved_token(self) -> str:
        with self._account_lock:
            user = self.user or self._auth_output("config", "get", "user", "--host", self.host)
            if self._bind_account:
                self.user = user
        return self._auth_output("auth", "token", "--hostname", self.host, "--user", user)

    def _auth_output(self, *arguments: str) -> str:
        try:
            result = subprocess.run(  # noqa: S603  Trusted executable; credentials stay in captured memory.
                [self.executable, *arguments],
                capture_output=True,
                timeout=self.timeout,
                env=self.environment,
                check=False,
            )
            output = result.stdout.decode("utf-8").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UnavailableError(
                "gh did not return the saved GitHub authentication", backend=detail(GitHubReason.REQUEST_FAILED)
            ) from exc
        except UnicodeError as exc:
            raise UnauthenticatedError(
                "saved GitHub authentication is unavailable", backend=detail(GitHubReason.CREDENTIAL_UNAVAILABLE)
            ) from exc
        if result.returncode or not output:
            raise UnauthenticatedError(
                "saved GitHub authentication is unavailable", backend=detail(GitHubReason.CREDENTIAL_UNAVAILABLE)
            )
        return output

    @contextmanager
    def write_scope(self) -> Iterator[None]:
        """Use the operation's initial credential without invalidating a confirmed write."""
        if self._token.get() is not None:
            yield
            return
        token = self._token.set(self._saved_token())
        try:
            yield
        finally:
            self._token.reset(token)

    def credential_key(self) -> str | None:
        """Hash only the credential captured by the active operation scope."""
        token = self._token.get()
        return hashlib.sha256(token.encode()).hexdigest() if token is not None else None

    def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        """Execute an API request without a shell or ambient authentication overrides."""
        return self.request_with_headers(endpoint, method, body)[0]

    def request_with_headers(
        self, endpoint: str, method: str = "GET", body: dict | None = None
    ) -> tuple[dict, Mapping[str, str]]:
        """Execute an API request and keep the headers gh prints with --include."""
        args = self._arguments(endpoint, method, body)
        try:
            process = subprocess.run(  # noqa: S603  Trusted executable; arguments bypass the shell.
                args,
                input=json.dumps(body).encode() if body is not None else None,
                capture_output=True,
                timeout=self.timeout,
                env=self._request_environment(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _unconfirmed("GitHub request did not return a confirmed result", GitHubReason.REQUEST_FAILED) from exc
        status, headers, response = _split_response(process.stdout)
        if process.returncode:
            if process.returncode == _AUTHENTICATION_REQUIRED:
                raise UnauthenticatedError(
                    "saved GitHub authentication is unavailable", backend=detail(GitHubReason.CREDENTIAL_UNAVAILABLE)
                )
            if endpoint == "graphql" and (failure := _query_failure(response, status, headers)) is not None:
                return failure, headers
            # The response status line is authoritative; gh's message is the fallback when none arrived.
            stderr = process.stderr.decode("utf-8", errors="replace")
            raise _rejection(
                status or http_status(stderr),
                stderr,
                headers,
                method=method,
                creation=_repository_creation(endpoint, method),
            )
        return _decode(response), headers

    def read_blob(self, endpoint: str, maximum: int) -> bytes:
        """Read raw blob bytes with memory bounded by the expected size."""
        if maximum < 0:
            raise ValueError("Git blob limit must be nonnegative")
        args = [*self._arguments(endpoint, "GET", None), "--header", "Accept: application/vnd.github.raw+json"]
        try:
            with tempfile.TemporaryFile() as output:
                process = subprocess.run(  # noqa: S603  Trusted executable; arguments bypass the shell.
                    args,
                    stdout=output,
                    stderr=subprocess.PIPE,
                    timeout=self.timeout,
                    env=self._request_environment(),
                    check=False,
                )
                output.seek(0)
                raw = output.read(maximum + _HEADER_BYTES + 1)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _unconfirmed("GitHub request did not return a confirmed result", GitHubReason.REQUEST_FAILED) from exc
        status, headers, content = _split_response(raw)
        if process.returncode:
            if process.returncode == _AUTHENTICATION_REQUIRED:
                raise UnauthenticatedError(
                    "saved GitHub authentication is unavailable", backend=detail(GitHubReason.CREDENTIAL_UNAVAILABLE)
                )
            stderr = process.stderr.decode("utf-8", errors="replace")
            raise _rejection(status or http_status(stderr), stderr, headers, method="GET")
        if len(content) > maximum:
            raise InvalidStoredDataError(
                "GitHub returned an oversized Git blob", backend=detail(GitHubReason.INVALID_RESPONSE)
            )
        return content

    def rewrite_history(
        self, snapshot: Snapshot, files: dict[str, File | None], path: str, message: str, verify: Callable[[], None], /
    ) -> None:
        """Replace the verified default branch using the credential pinned by the write scope."""
        repo = snapshot.repository.removeprefix("repos/")
        remote = f"https://{self.host}/{repo}.git"
        account = self.request("user")
        domain = "users.noreply." + self.host
        publish_deletion(
            snapshot,
            files,
            path,
            message,
            remote=remote,
            email=f"{account['id']}+{account['login']}@{domain}",
            environment=self.git_environment(remote),
            verify=verify,
        )

    def git_environment(self, remote: str) -> dict[str, str]:
        """Scope the pinned credential to one HTTPS repository and disallow redirects."""
        token = self._token.get()
        if token is None:
            raise RuntimeError("Git access requires a pinned GitHub credential")
        authorization = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        network = {
            key: value
            for key, value in self.environment.items()
            if key.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
        }
        for key, fallback in (("GIT_SSL_CAINFO", "SSL_CERT_FILE"), ("GIT_SSL_CAPATH", "SSL_CERT_DIR")):
            if value := self.environment.get(key) or self.environment.get(fallback):
                network[key] = value
        return {
            **network,
            "PATH": self.environment.get("PATH", os.defpath),
            "LC_ALL": "C",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": f"http.{remote}.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {authorization}",
            "GIT_CONFIG_KEY_1": "http.followRedirects",
            "GIT_CONFIG_VALUE_1": "false",
        }

    def _request_environment(self) -> dict[str, str]:
        if token := self._token.get() or (self._saved_token() if self.user is not None else None):
            return {**self.environment, "GH_TOKEN": token, "GH_ENTERPRISE_TOKEN": token}
        return self.environment

    def _arguments(self, endpoint: str, method: str, body: dict | None) -> list[str]:
        _check_endpoint(endpoint)
        args = [self.executable, "api", "--hostname", self.host, "--method", method, endpoint, "--include"]
        if _contents_request(endpoint, method):
            args += ["--header", "Accept: application/vnd.github.object+json", "--jq", "{type,sha,size,download_url}"]
        elif _text_match_request(endpoint, method):
            args += ["--header", "Accept: application/vnd.github.text-match+json"]
        if body is not None:
            args += ["--input", "-"]
        return args


class HttpApi(GhApi):
    """Send host-bound requests through an injected pool using saved gh authentication."""

    def __init__(  # noqa: PLR0913
        self,
        host: str,
        executable: str,
        environment: Mapping[str, str],
        client: httpx.Client,
        *,
        user: str | None = None,
        bind_account: bool = False,
    ) -> None:
        super().__init__(host, executable, environment, user=user, bind_account=bind_account)
        self.client = client
        cloud = host == "github.com" or host.endswith(".ghe.com")
        root = f"https://api.{host}" if cloud else f"https://{host}"
        self.rest_url = root + ("/" if cloud else "/api/v3/")
        self.graphql_url = root + ("/graphql" if cloud else "/api/graphql")

    def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        """Reuse HTTPS connections without redirects or automatic mutation retries."""
        return self.request_with_headers(endpoint, method, body)[0]

    def request_with_headers(
        self, endpoint: str, method: str = "GET", body: dict | None = None
    ) -> tuple[dict, Mapping[str, str]]:
        """Reuse HTTPS connections and keep the response headers."""
        _check_endpoint(endpoint)
        mutation = _mutation(endpoint, method, body)
        credential = self._token.get() or self._saved_token()
        headers = {"Authorization": "Bearer " + credential, "Accept": "application/vnd.github+json"}
        if _contents_request(endpoint, method):
            headers["Accept"] = "application/vnd.github.object+json"
        elif _text_match_request(endpoint, method):
            headers["Accept"] = "application/vnd.github.text-match+json"
        url = self.graphql_url if endpoint == "graphql" else self.rest_url + endpoint
        try:
            with self.client.stream(method, url, headers=headers, json=body, follow_redirects=False) as response:
                raw = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    raw.extend(chunk)
                    if len(raw) > RESPONSE_LIMIT:
                        oversized = UnavailableError if mutation else InvalidStoredDataError
                        raise oversized(
                            "GitHub response exceeds the response size limit",
                            backend=detail(GitHubReason.INVALID_RESPONSE),
                        )
                status = response.status_code
                received = {name.lower(): value for name, value in response.headers.items()}
        except httpx.HTTPError:
            raise _unconfirmed(
                "GitHub request did not return a confirmed result", GitHubReason.REQUEST_FAILED
            ) from None
        # GitHub reports GraphQL errors, including rate limits, with any status.
        if endpoint == "graphql" and (failure := _query_failure(bytes(raw), status, received)):
            return failure, received
        if not httpx.codes.is_success(status):
            message = bytes(raw[:_MESSAGE_BYTES]).decode("utf-8", errors="replace")
            raise _rejection(
                status,
                message,
                received,
                method=method,
                creation=_repository_creation(endpoint, method),
            )
        result = _decode(bytes(raw))
        if _contents_request(endpoint, method):
            result = {key: result.get(key) for key in ("type", "sha", "size", "download_url")}
        return result, received

    def read_blob(self, endpoint: str, maximum: int) -> bytes:
        """Stream raw blob bytes through the pool, bounded by the expected size."""
        if maximum < 0:
            raise ValueError("Git blob limit must be nonnegative")
        _check_endpoint(endpoint)
        credential = self._token.get() or self._saved_token()
        headers = {"Authorization": "Bearer " + credential, "Accept": "application/vnd.github.raw+json"}
        url = self.rest_url + endpoint
        try:
            with self.client.stream("GET", url, headers=headers, follow_redirects=False) as response:
                status = response.status_code
                received = {name.lower(): value for name, value in response.headers.items()}
                success = httpx.codes.is_success(status)
                raw = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    raw.extend(chunk)
                    if not success and len(raw) >= _MESSAGE_BYTES:
                        break
                    if success and len(raw) > maximum:
                        raise InvalidStoredDataError(
                            "GitHub returned an oversized Git blob", backend=detail(GitHubReason.INVALID_RESPONSE)
                        )
        except httpx.HTTPError:
            raise _unconfirmed(
                "GitHub request did not return a confirmed result", GitHubReason.REQUEST_FAILED
            ) from None
        if not success:
            message = bytes(raw[:_MESSAGE_BYTES]).decode("utf-8", errors="replace")
            raise _rejection(status, message, received, method="GET")
        return bytes(raw)
