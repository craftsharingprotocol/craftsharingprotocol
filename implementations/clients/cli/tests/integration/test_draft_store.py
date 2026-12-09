"""The draft store: its server entry, its metadata, and its creation by csp init workspace."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from csp_sdk.backend import StoreAudience
from csp_sdk.errors import AlreadyExistsError, InvalidStoredDataError, MissingRequiredMethodError, PermissionDeniedError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import validate_store

from csp.ops.draft_store import create_draft_store, draft_metadata
from csp.ops.results import error_text
from csp.workflow.init import run_workspace_init
from csp.workspace import Workspace
from tests.config_helpers import write_config

CREATOR = "local/0123456789ab"


def _uri(path: Path) -> StoreUri:
    return StoreUri(("csp+" + path.resolve().as_uri()))


def _workspace(root: Path, **config: object) -> Workspace:
    root.mkdir(parents=True, exist_ok=True)
    if config:
        write_config(root, "config.yml", yaml.safe_dump(config), encoding="utf-8")
    return Workspace(root=root)


class _Client:
    """A Client stand-in recording store creation and resolving the store afterwards."""

    def __init__(
        self, error: Exception | None = None, *, resolve_error: Exception | None = None, scope: str | None = "personal"
    ) -> None:
        self.created: list[tuple] = []

        def create(store: StoreUri, metadata: bytes, audience: StoreAudience) -> None:
            self.created.append((store, metadata, audience))
            if error is not None:
                raise error

        def resolve(store: StoreUri) -> SimpleNamespace:
            if resolve_error is not None:
                raise resolve_error
            return SimpleNamespace(store_audience=StoreAudience(scope=scope) if scope is not None else None)

        self.store_creator = SimpleNamespace(create=create)
        self.store_resolver = SimpleNamespace(resolve=resolve)


# Server entry and metadata


def test_draft_server_is_the_file_backend_rooted_at_the_store_parent(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    creator = str(ws.identity.choose_draft())
    name, entry = ws.draft_server()
    assert name == "file"
    root = str((tmp_path / "vault" / "data" / "drafts").resolve())
    expected = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", root, "--user-uri", creator]
    assert entry.command == expected
    assert entry.schemes == ("csp+file",)


def test_draft_metadata_is_a_valid_store_document(tmp_path: Path) -> None:
    store = _uri(tmp_path / "store")
    validate_store(draft_metadata(store, CREATOR), store)


# Creation through the Client


def test_creation_is_private(tmp_path: Path) -> None:
    store, client = _uri(tmp_path), _Client()
    create_draft_store(client, store, b"{}")
    assert client.created == [(store, b"{}", StoreAudience(scope="personal"))]


def test_an_existing_store_is_not_an_error(tmp_path: Path) -> None:
    create_draft_store(_Client(AlreadyExistsError("a store already exists")), _uri(tmp_path), b"{}")


def test_a_backend_failure_preserves_the_sdk_error(tmp_path: Path) -> None:
    error = PermissionDeniedError("filesystem access denied")
    with pytest.raises(PermissionDeniedError) as caught:
        create_draft_store(_Client(error), _uri(tmp_path), b"{}")
    assert caught.value is error


def test_an_existing_entry_that_does_not_resolve_is_an_error(tmp_path: Path) -> None:
    error = InvalidStoredDataError("damaged")
    client = _Client(AlreadyExistsError("a store already exists"), resolve_error=error)
    with pytest.raises(InvalidStoredDataError) as caught:
        create_draft_store(client, _uri(tmp_path), b"{}")
    assert caught.value is error


def test_a_store_that_is_not_private_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="the store audience is public, not personal"):
        create_draft_store(_Client(scope="public"), _uri(tmp_path), b"{}")


@pytest.mark.parametrize(("role", "method"), [("store_creator", "stores/create"), ("store_resolver", "stores/resolve")])
def test_a_backend_without_a_needed_method_is_a_clear_error(tmp_path: Path, role: str, method: str) -> None:
    client = _Client()
    setattr(client, role, None)
    store = _uri(tmp_path)
    with pytest.raises(MissingRequiredMethodError, match=f"does not advertise {method}") as caught:
        create_draft_store(client, store, b"{}")
    assert str(store) in str(caught.value)
    assert not caught.value.retryable
    assert client.created == []


# Server root


def test_the_default_root_is_created_private(tmp_path: Path) -> None:
    _workspace(tmp_path).draft_store_fs_provider().prepare()
    assert stat.S_IMODE((tmp_path / "vault" / "data" / "drafts").stat().st_mode) == 0o700


def test_a_configured_missing_root_is_created(tmp_path: Path) -> None:
    store = tmp_path / "elsewhere" / "nested" / "store"
    ws = _workspace(tmp_path / "ws", **{"draft_store": {"store_uri": str(_uri(store))}})
    ws.draft_server()
    assert store.parent.is_dir()
    assert not store.exists()


def test_a_root_that_cannot_be_created_names_it(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    ws = _workspace(tmp_path / "ws", **{"draft_store": {"store_uri": str(_uri(blocker / "drafts" / "store"))}})
    with pytest.raises(ValueError, match=r"draft store root .*drafts cannot be created"):
        ws.draft_server()


# csp init workspace, with the real file backend


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def test_workspace_init_creates_the_draft_store_once(home: Path) -> None:
    ws = _workspace(home / ".csp")

    assert run_workspace_init(ws).success is True
    path = ws.root / "vault" / "data" / "drafts" / "store" / ".csp_store" / "csp_store.json"
    metadata = json.loads(path.read_bytes())
    assert metadata["name"] == "draft"
    assert metadata["curator"] == {"uri": ws.identity.draft()}
    validate_store(path.read_bytes(), _uri(ws.root / "vault" / "data" / "drafts" / "store"))
    first = path.stat()

    assert run_workspace_init(ws).success is True
    second = path.stat()
    assert (second.st_ino, second.st_mtime_ns) == (first.st_ino, first.st_mtime_ns)


@pytest.mark.parametrize("timeout", [None, 5])
def test_workspace_init_uses_the_configured_backend_timeout(
    home: Path, monkeypatch: pytest.MonkeyPatch, timeout
) -> None:
    from contextlib import contextmanager

    from csp_sdk.client import stdio

    from csp.formats.servers import StdioServerDef

    ws = _workspace(home / ".csp")
    ws.servers_fs_provider().add(
        "local",
        StdioServerDef(
            uri_prefixes=["csp+file://"],
            command=[sys.executable, "-m", "csp_backend_file", "serve", "--stdio"],
            timeout=timeout,
        ),
    )
    observed = []
    open_stdio = stdio.open_stdio

    @contextmanager
    def open_backend(registration, *, timeout, download=None):
        observed.append(timeout)
        with open_stdio(registration, timeout=timeout, download=download) as backend:
            yield backend

    monkeypatch.setattr(stdio, "open_stdio", open_backend)

    assert run_workspace_init(ws).success is True
    assert observed == [30.0 if timeout is None else timeout]
    assert (ws.root / "vault" / "data" / "drafts" / "store" / ".csp_store" / "csp_store.json").is_file()


def test_workspace_init_rejects_a_damaged_store_and_leaves_it_untouched(home: Path) -> None:
    ws = _workspace(home / ".csp")
    damaged = ws.root / "vault" / "data" / "drafts" / "store" / ".csp_store"
    damaged.mkdir(parents=True)
    damaged.chmod(0o700)

    result = run_workspace_init(ws)

    assert result.success is False
    assert result.steps[-1].step == "draft-store"
    error = result.steps[-1].error
    assert error is not None
    assert "InvalidStoredData" in error_text(error)
    assert list(damaged.iterdir()) == []


def test_workspace_init_creates_a_missing_configured_root(home: Path) -> None:
    store = home / "elsewhere" / "nested" / "store"
    ws = _workspace(home / ".csp", **{"draft_store": {"store_uri": str(_uri(store))}})

    assert run_workspace_init(ws).success is True
    assert (store / ".csp_store" / "csp_store.json").is_file()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_workspace_init_stops_at_an_unwritable_root(home: Path) -> None:
    root = home / "locked"
    root.mkdir(mode=0o500)
    ws = _workspace(home / ".csp", **{"draft_store": {"store_uri": str(_uri(root / "store"))}})
    try:
        result = run_workspace_init(ws)
        assert result.success is False
        assert result.steps[-1].step == "draft-store"
        error = result.steps[-1].error
        assert error is not None
        assert "PermissionDenied" in error_text(error)
        assert list(root.iterdir()) == []
    finally:
        root.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_workspace_init_stops_when_the_root_cannot_be_created(home: Path) -> None:
    locked = home / "locked"
    locked.mkdir(mode=0o500)
    ws = _workspace(home / ".csp", **{"draft_store": {"store_uri": str(_uri(locked / "drafts" / "store"))}})
    try:
        result = run_workspace_init(ws)
        assert result.success is False
        assert result.steps[-1].step == "draft-store"
        assert "cannot be created" in str(result.steps[-1].error)
        assert list(locked.iterdir()) == []
    finally:
        locked.chmod(0o700)


def test_draft_store_requires_observed_personal_access(tmp_path: Path) -> None:
    """Unverified access cannot authorize storing a private draft."""
    with pytest.raises(RuntimeError, match="audience is unavailable"):
        create_draft_store(_Client(scope=None), _uri(tmp_path), b"{}")


def test_workspace_init_generates_a_local_draft_identity_when_none_is_given(home: Path) -> None:
    ws = _workspace(home / ".csp")

    assert run_workspace_init(ws).success is True

    chosen = ws.identity.draft()
    assert re.fullmatch(r"local/[0-9a-f]{12}", chosen)
    path = ws.root / "vault" / "data" / "drafts" / "store" / ".csp_store" / "csp_store.json"
    assert json.loads(path.read_bytes())["curator"] == {"uri": chosen}


def test_workspace_init_uses_the_draft_identity_it_is_given(home: Path) -> None:
    ws = _workspace(home / ".csp")

    assert run_workspace_init(ws, "github.com/alice").success is True

    assert ws.identity.draft() == "github.com/alice"
    path = ws.root / "vault" / "data" / "drafts" / "store" / ".csp_store" / "csp_store.json"
    assert json.loads(path.read_bytes())["curator"] == {"uri": "github.com/alice"}
    _, entry = ws.draft_server()
    assert entry.command[entry.command.index("--user-uri") + 1] == "github.com/alice"


def test_workspace_init_keeps_a_chosen_draft_identity_when_run_again(home: Path) -> None:
    ws = _workspace(home / ".csp")
    assert run_workspace_init(ws, "github.com/alice").success is True

    assert run_workspace_init(ws).success is True

    assert ws.identity.draft() == "github.com/alice"


def test_workspace_init_rejects_a_draft_identity_that_is_not_an_identity(home: Path) -> None:
    ws = _workspace(home / ".csp")

    result = run_workspace_init(ws, "alice")

    assert result.success is False
    assert [step.step for step in result.steps if step.status == "error"] == ["draft-identity"]
    assert ws.identity.draft_user_uri() is None
    assert not (ws.root / "vault" / "data" / "drafts" / "store").exists()


@pytest.mark.parametrize("plugin", [False, True])
def test_workspace_init_command_accepts_a_draft_user_uri(home: Path, plugin: bool) -> None:
    from typer.testing import CliRunner

    from csp.cli import app

    args = ["--workspace", str(home / ".csp"), "init", "workspace", "--draft-user-uri", "github.com/alice"]
    runner = CliRunner()
    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    if plugin:
        result = runner.invoke(app, ["--workspace", str(home / ".csp"), "init", "plugin"])
        assert result.exit_code == 0, result.output
    ws = Workspace(root=home / ".csp")
    assert ws.identity.draft() == "github.com/alice"
    assert ws.claude_settings.exists() == plugin
