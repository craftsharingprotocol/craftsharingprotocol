"""Attaching the draft store to the file backend, and the commands that need it."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml
from csp_sdk.backend import StoreAudience
from csp_sdk.backend.search import SearchQuery, SearchRequest
from csp_sdk.client import MemoryIndexState
from csp_sdk.model.craft_document import encode_craft_document
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.servers import StdioServerDef
from csp.formats.store import StoreRegistration
from csp.ops.backend_connection import connect_backends
from csp.ops.draft_store import FILE_SERVER, draft_metadata, with_draft
from csp.workflow.init import run_workspace_init
from csp.workspace import Workspace
from csp.workspace.providers.craft_submission_fs import read_revision
from tests.config_helpers import config_file, write_config

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
OWN = ["csp-backend-file", "serve", "--stdio", "--root", "/srv/crafts", "--user-uri", "work.example/alice"]
runner = CliRunner()


def _invoke(ws: Path, *command: str):  # noqa: ANN202
    return runner.invoke(app, ["--workspace", str(ws), *command])


def _store(ws: Path) -> StoreUri:
    return StoreUri(("csp+" + (ws / "vault" / "data" / "drafts" / "store").resolve().as_uri()))


def _servers(ws: Path, servers: dict) -> None:
    write_config(ws, "servers.yml", yaml.safe_dump({"servers": servers}), encoding="utf-8")


def _entry(command: list[str] = OWN, scheme: str | list[str] = "csp+file") -> StdioServerDef:
    return StdioServerDef(
        uri_prefixes=[value + "://" for value in ([scheme] if isinstance(scheme, str) else scheme)], command=command
    )


@pytest.fixture
def ws(draft_workspace: Path) -> Path:
    return draft_workspace


# Attaching


def test_without_a_file_entry_the_file_backend_is_added_last(tmp_path: Path) -> None:
    configured = {"github": StdioServerDef(uri_prefixes=["csp+https://"], command=["serve"])}
    name, servers = with_draft(configured, tmp_path, "local/0123456789ab")
    assert name == FILE_SERVER
    assert list(servers) == ["github", FILE_SERVER]
    command = servers[FILE_SERVER].command
    assert command[command.index("--root") + 1] == str(tmp_path)
    assert command[command.index("--user-uri") + 1] == "local/0123456789ab"


def test_a_file_entry_is_extended_and_keeps_its_name_and_place(tmp_path: Path) -> None:
    configured = {"local": _entry(), "github": StdioServerDef(uri_prefixes=["csp+https://"], command=["serve"])}
    name, servers = with_draft(configured, tmp_path, "local/0123456789ab")
    assert name == "local"
    assert list(servers) == ["local", "github"]
    assert servers["local"].command == [*OWN[:-2], "--root", str(tmp_path), "--user-uri", "local/0123456789ab"]


def test_the_root_is_added_even_when_an_existing_root_covers_it(tmp_path: Path) -> None:
    command = ["csp-backend-file", "serve", "--stdio", "--root", str(tmp_path.parent)]
    _, servers = with_draft({"local": _entry(command)}, tmp_path, "local/0123456789ab")
    assert servers["local"].command == [*command, "--root", str(tmp_path), "--user-uri", "local/0123456789ab"]


def test_the_draft_launch_uses_only_the_creator(tmp_path: Path) -> None:
    _, servers = with_draft({"local": _entry()}, tmp_path, "local/0123456789ab")
    command = servers["local"].command
    writers = [command[at + 1] for at, argument in enumerate(command) if argument == "--user-uri"]
    assert writers == ["local/0123456789ab"]


def test_a_file_entry_keeps_its_timeout(tmp_path: Path) -> None:
    _, servers = with_draft(
        {"local": StdioServerDef(uri_prefixes=["csp+file://"], command=OWN, timeout=5)}, tmp_path, "u"
    )
    assert servers["local"].timeout == 5


@pytest.mark.parametrize(
    "command",
    [
        ["uv", "run", "--project", "/x/csp-backend-file", "csp-backend-file", "serve", "--stdio", "--root", "/srv"],
        ["python", "-m", "csp_backend_file", "serve", "--stdio", "--root", "/srv"],
    ],
    ids=["launcher", "module"],
)
def test_the_file_backend_is_found_behind_a_launcher(tmp_path: Path, command: list[str]) -> None:
    _, servers = with_draft({"local": _entry(command)}, tmp_path, "u")
    assert servers["local"].command[: len(command)] == command


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ({"a": _entry(), "b": _entry()}, r"all serve the 'csp\+file' scheme"),
        ({"local": _entry(scheme=["csp+https", "csp+file"])}, r"serving only 'csp\+file'"),
        ({"local": _entry(["other-backend", "serve"])}, "must run 'csp-backend-file serve --stdio'"),
        ({"local": _entry(["csp-backend-file", "serve"])}, "must run 'csp-backend-file serve --stdio'"),
        ({FILE_SERVER: StdioServerDef(uri_prefixes=["csp+https://"], command=["serve"])}, "the name is needed"),
    ],
    ids=["two-file-entries", "mixed-schemes", "other-command", "not-stdio", "name-taken"],
)
def test_an_entry_that_cannot_serve_the_draft_store_is_rejected(tmp_path: Path, entries: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        with_draft(entries, tmp_path, "u")


# Workspace


def test_the_server_list_is_servers_yml_unless_drafts_are_asked_for(tmp_path: Path) -> None:
    _servers(tmp_path, {"local": {"uri_prefixes": ["csp+file://"], "command": OWN}})
    workspace = Workspace(root=tmp_path)
    assert workspace.rpc_servers() == {"local": _entry()}
    assert not (tmp_path / "local").exists()
    assert not (tmp_path / "local_user_id").exists()


def test_asking_for_drafts_creates_the_root_but_not_the_store(tmp_path: Path) -> None:
    servers = Workspace(root=tmp_path).rpc_servers(drafts=True)
    assert list(servers) == [FILE_SERVER]
    assert (tmp_path / "vault" / "data" / "drafts").is_dir()
    assert not (tmp_path / "vault" / "data" / "drafts" / "store").exists()


def test_an_invalid_draft_store_uri_only_matters_when_drafts_are_asked_for(tmp_path: Path) -> None:
    write_config(
        tmp_path, "config.yml", yaml.safe_dump({"draft_store": {"store_uri": "csp+https://github.com/alice/drafts"}})
    )
    workspace = Workspace(root=tmp_path)
    assert workspace.rpc_servers() == {}
    with pytest.raises(ValueError, match="draft_store.store_uri"):
        workspace.rpc_servers(drafts=True)


# Commands, with the real file backend


def test_search_does_not_include_the_draft_store(ws: Path) -> None:
    result = _invoke(ws, "craft", "search", "retry")
    assert result.exit_code == 2
    assert "No backend servers configured" in result.output


def test_stores_resolves_the_draft_store_through_the_built_in_file_server(ws: Path) -> None:
    result = _invoke(ws, "--output", "json", "store", "--server", FILE_SERVER, "resolve", str(_store(ws)))
    assert result.exit_code == 0, result.output
    assert '"audience":{"scope":"personal"}' in result.output
    assert '"name":"draft"' in result.output


def test_stores_resolves_the_draft_store_through_a_configured_file_server(ws: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(other), "--root", str(ws)]
    _servers(ws, {"local": {"uri_prefixes": ["csp+file://"], "command": command}})
    result = _invoke(ws, "--output", "json", "store", "--server", "local", "resolve", str(_store(ws)))
    assert result.exit_code == 0, result.output
    assert '"name":"draft"' in result.output
    assert "not configured" in _invoke(ws, "store", "--server", FILE_SERVER, "resolve", str(_store(ws))).output


def test_crafts_show_routes_the_draft_store_to_the_file_server(ws: Path) -> None:
    result = _invoke(ws, "craft", "show", str(CraftUri(_store(ws), ID)))
    assert result.exit_code == 1
    assert "fetch failed" in result.output
    assert "no backend is configured" not in result.output


def test_crafts_show_does_not_attach_the_draft_store_for_another_file_store(ws: Path, tmp_path: Path) -> None:
    elsewhere = StoreUri(("csp+" + (tmp_path / "elsewhere" / "store").as_uri()))
    result = _invoke(ws, "craft", "show", str(CraftUri(elsewhere, ID)))
    assert result.exit_code == 1
    assert "no matching trusted registration" in result.output


@pytest.mark.parametrize(
    "command",
    [
        ["store", "--server", FILE_SERVER, "resolve", "{store}"],
        ["craft", "show", "{store}#" + ID],
    ],
    ids=["store", "crafts-show"],
)
def test_a_missing_draft_store_is_reported_by_the_backend_like_any_store(tmp_path: Path, command: list[str]) -> None:
    store = str(_store(tmp_path))
    result = _invoke(tmp_path, *(part.format(store=store) for part in command))
    assert result.exit_code == 1
    assert "NotFound" in result.output
    assert not (tmp_path / "vault" / "data" / "drafts" / "store").exists()


def test_other_servers_leave_the_drafts_alone(tmp_path: Path) -> None:
    _servers(tmp_path, {"github": {"uri_prefixes": ["csp+https://"], "command": ["never-run"]}})
    assert _invoke(tmp_path, "store", "--server", "github", "search").exit_code == 1
    assert not (tmp_path / "local").exists()


def test_a_file_entry_that_cannot_serve_the_draft_store_fails_the_commands_that_need_it(ws: Path) -> None:
    _servers(ws, {"local": {"uri_prefixes": ["csp+file://"], "command": ["other-backend", "serve"]}})
    result = _invoke(ws, "store", "--server", "local", "resolve", str(_store(ws)))
    assert result.exit_code == 1
    assert "must run 'csp-backend-file serve --stdio'" in result.output


def test_search_attaches_the_draft_store_when_it_is_named(ws: Path) -> None:
    result = _invoke(ws, "craft", "search", "--store", str(_store(ws)), "retry")
    assert result.exit_code == 1
    assert "backend_scope_mismatch" not in result.output
    assert "No backend servers configured" not in result.output


def test_browse_empty_draft_store_succeeds(ws: Path) -> None:
    result = _invoke(ws, "--output", "json", "craft", "search", "--store", str(_store(ws)))

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"pattern": None, "total_hits": 0, "hits": [], "errors": [], "skipped": []}


@pytest.mark.parametrize("output", ["plain", "rich", "json"])
def test_browse_published_draft_returns_description(ws: Path, tmp_path: Path, output: str) -> None:
    creator = Workspace(root=ws).identity.choose_draft()
    candidate = _candidate(tmp_path / "candidate", ID, creator)
    published = _invoke(
        ws,
        "craft",
        "publish",
        str(candidate),
        "--approved-revision",
        read_revision(Path(candidate)).digest,
        "--store",
        str(_store(ws)),
    )
    assert published.exit_code == 0, published.output

    result = _invoke(ws, "--output", output, "craft", "search", "--store", str(_store(ws)))

    assert result.exit_code == 0, result.output
    assert "draft-writer" in result.output
    assert "Checks who writes to the draft store" in result.output
    if output == "json":
        report = json.loads(result.stdout)
        assert report["hits"][0]["matches"] == []
        assert report["errors"] == report["skipped"] == []


def test_search_attaches_the_draft_store_when_it_is_a_registered_source(ws: Path) -> None:
    added = _invoke(ws, "store", "--server", FILE_SERVER, "sources", "add", str(_store(ws)))
    assert added.exit_code == 0, added.output
    result = _invoke(ws, "craft", "search", "retry")
    assert result.exit_code == 1
    assert "No backend servers configured" not in result.output
    assert "fault" not in result.output


@pytest.mark.parametrize(
    ("command", "exit_code"),
    [
        (["store", "--server", "local", "resolve", "{store}"], 1),
        (["craft", "show", "{store}#" + ID], 1),
        (["craft", "search", "--store", "{store}", "retry"], 2),
    ],
    ids=["store", "crafts-show", "crafts-search"],
)
def test_an_invalid_draft_setting_does_not_block_an_unrelated_file_store(
    ws: Path, tmp_path: Path, command: list[str], exit_code: int
) -> None:
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    entry = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(other)]
    _servers(ws, {"local": {"uri_prefixes": ["csp+file://"], "command": entry}})
    write_config(ws, "config.yml", yaml.safe_dump({"draft_store": {"store_uri": "gh:alice/drafts"}}))
    store = "csp+" + (other / "store").resolve().as_uri()
    result = _invoke(ws, *(part.format(store=store) for part in command))
    assert "draft_store.store_uri" not in result.output
    assert result.exit_code == exit_code


def _candidate(directory: Path, craft_id: str, creator: str, name: str = "draft-writer") -> Path:
    """Write a complete revision whose creation event names *creator*."""
    event = {
        "action": "created",
        "at": "2026-11-04T00:00:00.000Z",
        "by": creator,
        "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
    }
    data = {
        "csp_spec": "0.19.0",
        "id": craft_id,
        "name": name,
        "description": "Checks who writes to the draft store",
        "kinds": ["procedure"],
        "applicability_contexts": ["Testing"],
        "tags": [],
        "provenance": [event],
    }
    craft = encode_craft_document(data, f"# {name}\n")
    manifest = {
        "csp_spec": "0.19.0",
        "craft_document": {"sha256": hashlib.sha256(craft).hexdigest(), "size": len(craft)},
    }
    directory.mkdir()
    (directory / "CRAFT.md").write_bytes(craft)
    (directory / "craft_manifest.json").write_bytes(canonical_json(manifest))
    return directory


def test_writes_to_the_draft_store_use_the_local_creator_not_the_github_identity(ws: Path, tmp_path: Path) -> None:
    creator = Workspace(root=ws).identity.choose_draft()
    candidate = _candidate(tmp_path / "candidate", ID, creator)
    store = str(_store(ws))
    result = _invoke(
        ws,
        "--user-uri",
        "github.com/alice",
        "--output",
        "json",
        "craft",
        "publish",
        str(candidate),
        "--approved-revision",
        read_revision(Path(candidate)).digest,
        "--store",
        store,
    )
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    found = _invoke(ws, "craft", "search", "--store", store, "draft-writer")
    assert found.exit_code == 0, found.output
    assert "draft-writer" in found.output


def test_writes_to_the_draft_store_succeed_when_the_entry_names_another_writer(ws: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(other)]
    _servers(ws, {"local": {"uri_prefixes": ["csp+file://"], "command": [*command, "--user-uri", "github.com/alice"]}})
    creator = Workspace(root=ws).identity.choose_draft()
    candidate = _candidate(tmp_path / "candidate", ID, creator)
    result = _invoke(
        ws,
        "--output",
        "json",
        "craft",
        "publish",
        str(candidate),
        "--approved-revision",
        read_revision(Path(candidate)).digest,
        "--store",
        str(_store(ws)),
    )
    assert result.exit_code == 0, f"{result.output} {result.exception}"


@pytest.mark.parametrize("server", [FILE_SERVER, "local"])
def test_draft_alias_attaches_the_backend_before_reads_and_writes(ws: Path, tmp_path: Path, server: str) -> None:
    workspace = Workspace(root=ws)
    store = _store(ws)
    workspace.vault.stores_fs_provider().configure(StoreRegistration(store, alias="drafts", destination=True))
    if server == "local":
        other = tmp_path / "other"
        other.mkdir(mode=0o700)
        command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(other)]
        _servers(ws, {server: {"uri_prefixes": ["csp+file://"], "command": command}})
    servers_path = config_file(ws, "servers.yml")
    before = servers_path.read_bytes() if servers_path.exists() else None
    creator = workspace.identity.choose_draft()
    candidate = _candidate(tmp_path / "candidate", ID, creator)

    published = _invoke(
        ws,
        "craft",
        "publish",
        str(candidate),
        "--approved-revision",
        read_revision(Path(candidate)).digest,
        "--store",
        "drafts",
    )
    assert published.exit_code == 0, published.output
    for command, suffix in (
        (["store", "--server", server, "resolve"], []),
        (["craft", "search", "--store"], ["draft-writer"]),
    ):
        by_uri = _invoke(ws, "--output", "json", *command, str(store), *suffix)
        by_alias = _invoke(ws, "--output", "json", *command, "drafts", *suffix)
        assert by_uri.exit_code == by_alias.exit_code == 0, f"{by_uri.output}\n{by_alias.output}"
        assert json.loads(by_uri.stdout) == json.loads(by_alias.stdout)
    assert (servers_path.read_bytes() if servers_path.exists() else None) == before


def _publish_sibling(workspace: Workspace, store: StoreUri, directory: Path) -> CraftUri:
    """Create *store* beside the draft store through the same backend, and publish one craft into it."""
    creator = str(workspace.identity.choose_draft())
    craft = CraftUri(store, new_craft_id())
    candidate = _candidate(directory, craft.id, creator, name="retry-sibling")
    name, entry = workspace.draft_server()
    with connect_backends({name: entry}, MemoryIndexState()) as client:
        client.store_creator.create(store, draft_metadata(store, creator), StoreAudience(scope="personal"))
        client.publisher.publish(craft, read_revision(candidate).files)
        control = client.search.search(SearchRequest(query=SearchQuery(text="retry"), limit=10, stores=(store,)))
    assert [hit.craft.name for hit in control.hits] == ["retry-sibling"]
    return craft


def _assert_search_stays_in_the_draft_store(ws: Path, tmp_path: Path) -> CraftUri:
    workspace = Workspace(root=ws)
    draft = _store(ws)
    sibling = StoreUri(
        ("csp+" + (draft_path := ws / "vault" / "data" / "drafts").resolve().joinpath("unrelated").as_uri())
    )
    creator = str(workspace.identity.choose_draft())
    candidate = _candidate(tmp_path / "draft-candidate", ID, creator, name="retry-draft")
    published = _invoke(
        ws,
        "--output",
        "json",
        "craft",
        "publish",
        str(candidate),
        "--approved-revision",
        read_revision(Path(candidate)).digest,
        "--store",
        str(draft),
    )
    assert published.exit_code == 0, f"{published.output} {published.exception}"
    other = _publish_sibling(workspace, sibling, tmp_path / "sibling-candidate")
    assert draft_path.is_dir()
    added = _invoke(ws, "store", "--server", FILE_SERVER, "sources", "add", str(draft))
    assert added.exit_code == 0, added.output
    for command in (["craft", "search", "retry"], ["craft", "search", "--store", str(draft), "retry"]):
        found = _invoke(ws, *command)
        assert found.exit_code == 0, found.output
        assert "retry-draft" in found.output
        assert "retry-sibling" not in found.output
        assert "fault" not in found.output.lower()
    return other


def test_search_does_not_return_a_store_that_sits_beside_the_draft_store(ws: Path, tmp_path: Path) -> None:
    sibling_craft = _assert_search_stays_in_the_draft_store(ws, tmp_path)
    shown = _invoke(ws, "craft", "show", str(sibling_craft))
    assert shown.exit_code == 1
    assert "no matching trusted registration" in shown.output


def test_search_stays_confined_when_the_draft_store_is_directly_under_a_crowded_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    crowded = tmp_path / "crowded"
    crowded.mkdir(mode=0o700)
    noise = crowded / "noise"
    noise.mkdir()
    for number in range(10_050):
        (noise / f"entry-{number}").touch()
    root = tmp_path / ".csp"
    root.mkdir()
    write_config(
        root,
        "config.yml",
        yaml.safe_dump({"draft_store": {"store_uri": ("csp+" + (crowded / "store").resolve().as_uri())}}),
    )
    assert run_workspace_init(Workspace(root=root)).success
    sibling = StoreUri(("csp+" + (crowded / "unrelated").resolve().as_uri()))
    creator = str(Workspace(root=root).identity.choose_draft())
    candidate = _candidate(tmp_path / "draft-candidate", ID, creator, name="retry-draft")
    draft = "csp+" + (crowded / "store").resolve().as_uri()
    published = _invoke(
        root,
        "--output",
        "json",
        "craft",
        "publish",
        str(candidate),
        "--approved-revision",
        read_revision(Path(candidate)).digest,
        "--store",
        draft,
    )
    assert published.exit_code == 0, f"{published.output} {published.exception}"
    _publish_sibling(Workspace(root=root), sibling, tmp_path / "sibling-candidate")
    found = _invoke(root, "craft", "search", "--store", draft, "retry")
    assert found.exit_code == 0, found.output
    assert "retry-draft" in found.output
    assert "retry-sibling" not in found.output
    assert "fault" not in found.output.lower()
