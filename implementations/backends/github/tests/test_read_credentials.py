"""Saved host authentication remains stable across tentative cached searches."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, local
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from csp_sdk.errors import BackendDetail, OperationError
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line

from csp_backend_github.api import GhApi
from csp_backend_github.factory import BackendFactory

SAVED_CREDENTIAL = "saved-example-credential"
PERMISSION_DENIED = 1003
UNAUTHENTICATED = 1010


def test_whoami_prefix_queries_only_the_selected_hosts_user_endpoint() -> None:
    """A namespace lookup uses its host's credential without fetching a repository."""
    public = MagicMock()
    enterprise = MagicMock()
    enterprise.request.return_value = {"login": "alice"}
    with BackendFactory() as factory:
        backend = factory.github(
            hosts=("github.com", "code.example.com"),
            apis={"github.com": public, "code.example.com": enterprise},
            cache_enabled=False,
        )
        result = Dispatcher(backend).call("auth/whoami", {"store_uri_prefix": "csp+https://code.example.com/team/"})

    assert result == {"user_uri": "code.example.com/alice"}
    enterprise.request.assert_called_once_with("user")
    public.request.assert_not_called()


@pytest.mark.parametrize("host", ["github.com", "code.example.com"])
def test_scope_pins_host_credentials_without_persisting_them(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    """Use only captured host credentials for API calls and keep them out of argv."""
    calls = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append((args, kwargs))
        output = {"config": b"alice\n", "auth": b"saved-example-credential\n", "api": b'{"ok":true}'}[args[1]]
        return subprocess.CompletedProcess(args, 0, output, b"")

    monkeypatch.setattr(subprocess, "run", run)
    api = GhApi(host, "/trusted/gh", {"GH_TOKEN": "ambient-example-credential"})
    assert api.credential_key() is None
    with api.read_scope(), api.read_scope():
        key = api.credential_key()
        assert key is not None
        assert SAVED_CREDENTIAL not in key
        assert api.request("graphql", "POST", {"query": "query { viewer { login } }"}) == {"ok": True}
        assert api.credential_key() == key

    assert api.credential_key() is None
    assert [args[1] for args, _ in calls] == ["config", "auth", "api", "config", "auth"]
    assert [args[3:] for args, _ in calls if args[1] == "auth"] == [["--hostname", host, "--user", "alice"]] * 2
    for args, _ in calls:
        assert host in args
        assert "saved-example-credential" not in args
    environment = calls[2][1]["env"]
    assert environment["GH_TOKEN"] == SAVED_CREDENTIAL
    assert environment["GH_ENTERPRISE_TOKEN"] == SAVED_CREDENTIAL
    assert "GH_TOKEN" not in api.environment
    api.request("user")
    assert "GH_TOKEN" not in calls[-1][1]["env"]


def test_login_change_rejects_result_and_resets_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved-account switch cannot release a result computed with another credential."""
    credentials = iter([b"first-example-credential", b"second-example-credential"])
    calls = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(kwargs)
        output = next(credentials) if args[1] == "auth" else b'{"ok":true}'
        return subprocess.CompletedProcess(args, 0, output, b"")

    monkeypatch.setattr(subprocess, "run", run)
    api = GhApi("github.com", "/trusted/gh", {})

    with pytest.raises(OperationError) as error, api.read_scope():
        pass

    assert error.value.code == "Unauthenticated"
    assert "example-credential" not in str(error.value)
    api.request("user")
    assert "GH_TOKEN" not in calls[-1]["env"]


@pytest.mark.parametrize(
    ("failure", "code", "reason"),
    [
        ("missing", "Unauthenticated", "credential_unavailable"),
        ("invalid-encoding", "Unauthenticated", "credential_unavailable"),
        ("timeout", "Unavailable", "request_failed"),
        ("no-executable", "Unavailable", "request_failed"),
    ],
)
def test_unavailable_credentials_fail_without_diagnostics(
    monkeypatch: pytest.MonkeyPatch, failure: str, code: str, reason: str
) -> None:
    """Capture failures hide subprocess output. A gh that never answered is not a signed-out caller."""

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        if failure == "no-executable":
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, int(failure == "missing"), b"\xff", b"private diagnostic")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(OperationError) as error, GhApi("github.com", "/trusted/gh", {}).read_scope():
        pytest.fail("read scope accepted unavailable credentials")

    assert error.value.code == code
    assert error.value.backend == BackendDetail(namespace="github", reason=reason)
    assert "private diagnostic" not in str(error.value)


def test_failed_read_releases_pinned_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exceptions inside a read cannot leak authentication into the next operation."""
    calls = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(kwargs)
        output = b"example-credential" if args[1] == "auth" else b'{"ok":true}'
        return subprocess.CompletedProcess(args, 0, output, b"")

    monkeypatch.setattr(subprocess, "run", run)
    api = GhApi("github.com", "/trusted/gh", {})

    with pytest.raises(ValueError, match="failed scan"), api.read_scope():
        raise ValueError("failed scan")

    api.request("user")
    assert "GH_TOKEN" not in calls[-1]["env"]


def test_parallel_scopes_keep_their_own_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shared API object must not mix credentials between concurrent searches."""
    barrier = Barrier(2)
    caller = local()
    api = GhApi("github.com", "/trusted/gh", {})

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[1:3] == ["config", "get"]:
            return subprocess.CompletedProcess(args, 0, b"alice", b"")
        if args[1] == "auth":
            return subprocess.CompletedProcess(args, 0, caller.credential.encode(), b"")
        barrier.wait(timeout=5)
        assert kwargs["env"]["GH_TOKEN"] == caller.credential
        return subprocess.CompletedProcess(args, 0, b'{"ok":true}', b"")

    monkeypatch.setattr(subprocess, "run", run)

    def read(credential: str) -> str:
        caller.credential = credential
        with api.read_scope():
            assert api.request("user") == {"ok": True}
        return credential

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(read, ["first-example-credential", "second-example-credential"])) == [
            "first-example-credential",
            "second-example-credential",
        ]


@pytest.mark.parametrize("changed", [False, True])
def test_store_search_pins_credentials_across_pages(monkeypatch: pytest.MonkeyPatch, *, changed: bool) -> None:
    """Store search releases paginated results only under unchanged saved credentials."""
    credentials = iter([SAVED_CREDENTIAL, "other-example-credential" if changed else SAVED_CREDENTIAL])
    stores = [f"alice/store-{number:03}" for number in range(101)]
    calls = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[1:3] == ["config", "get"]:
            return subprocess.CompletedProcess(args, 0, b"alice", b"")
        calls.append(args)
        if args[1] == "auth":
            return subprocess.CompletedProcess(args, 0, next(credentials).encode(), b"")
        assert args[6].startswith("search/code?")
        assert kwargs["env"]["GH_TOKEN"] == SAVED_CREDENTIAL
        page = int(parse_qs(urlsplit(args[6]).query)["page"][0])
        result = {
            "total_count": len(stores),
            "items": [
                {"path": ".csp_store/csp_store.json", "repository": {"full_name": name}}
                for name in stores[(page - 1) * 100 : page * 100]
            ],
        }
        return subprocess.CompletedProcess(args, 0, json.dumps(result).encode(), b"")

    monkeypatch.setattr(subprocess, "run", run)
    backend = BackendFactory().github(apis={"github.com": GhApi("github.com", "/trusted/gh", {})}, cache_enabled=False)
    reply = dispatch_line(
        Dispatcher(backend),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "stores/search", "params": {"limit": 101}}).encode(),
    )

    assert [args[1] for args in calls] == ["auth", "api", "api", "auth"]
    if changed:
        assert "result" not in reply
        assert reply["error"]["code"] == UNAUTHENTICATED
        assert reply["error"]["data"]["reason"] == "authentication_changed"
    else:
        assert reply["result"]["hits"] == [{"store": {"uri": f"csp+https://github.com/{name}"}} for name in stores]
