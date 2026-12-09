"""Store policy through the public CLI and the persisted registry."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import click
import pytest
import typer
import yaml
from click.testing import CliRunner as ClickRunner
from csp_sdk.model.identity import StoreUri
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.store_uri import parse_store_input
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from csp.workspace.store_registry import resolve_store_uri
from csp_cli_tools.command_reference import build_cli_reference_pages
from tests.config_helpers import config_file
from tests.fakes import register_destination

runner = CliRunner()
STORE = "csp+https://github.com/alice/crafts"
TEAM = "csp+https://github.com/acme/crafts"
HELP_COMMANDS = [
    ((), ["list", "sources", "destinations", "add", "remove", "search", "resolve", "create", "update"]),
    (("sources",), ["list", "add", "trust", "untrust", "remove"]),
    (("destinations",), ["list", "add", "set-default", "remove"]),
]


@pytest.fixture(autouse=True)
def backend(monkeypatch: pytest.MonkeyPatch):
    def forbidden(*args, **kwargs):
        pytest.fail(f"Local store configuration attempted an external operation: {args!r}")

    monkeypatch.setattr("subprocess.run", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    backend = SimpleNamespace(store_resolver=Mock())
    backend.store_resolver.resolve.side_effect = lambda uri: SimpleNamespace(store_uri=uri)

    @contextmanager
    def connect(*args, **kwargs):
        yield backend

    monkeypatch.setattr("csp.commands.stores_cmd.connect_backends", connect)
    return backend


def invoke(workspace: Path, *args: str):
    return runner.invoke(app, ["--workspace", str(workspace), "--output", "json", "store", *args])


def successful(workspace: Path, *args: str):
    result = invoke(workspace, *args)
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    return json.loads(result.stdout)


@pytest.mark.parametrize("group", ["sources", "destinations"])
def test_add_resolves_a_location_without_allocating_a_clone(tmp_path: Path, group: str, backend) -> None:
    result = successful(tmp_path, group, "add", "csp+custom://Case/Store", "--alias", "team")
    assert result == {
        "uri": "csp+custom://Case/Store",
        "alias": "team",
        "source": group == "sources",
        "trusted": False,
        "destination": group == "destinations",
        "default_destination": False,
    }
    assert successful(tmp_path, "list") == {"stores": [result]}
    persisted = yaml.safe_load((config_file(tmp_path, "stores.yml")).read_text())
    assert persisted["schema_version"] == 4
    assert "csp+custom://Case/Store" in persisted["stores"]
    assert [str(call.args[0]) for call in backend.store_resolver.resolve.call_args_list] == ["csp+custom://Case/Store"]
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()
    assert not (tmp_path / "stores").exists()
    assert not list(tmp_path.rglob(".git"))


@pytest.mark.parametrize("group", ["sources", "destinations"])
def test_add_requires_store_resolution_capability(tmp_path: Path, backend, group: str) -> None:
    backend.store_resolver = None
    result = invoke(tmp_path, group, "add", STORE)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "MissingRequiredMethod"
    assert not (tmp_path / "vault" / "config" / "stores.yml").exists()


def test_source_trust_is_explicit_and_preserved_on_readding(tmp_path: Path) -> None:
    source = successful(tmp_path, "sources", "add", STORE, "--alias", "mine")
    assert source["source"] is True
    assert source["trusted"] is False
    assert source["destination"] is False
    assert successful(tmp_path, "sources", "trust", "mine")["trusted"] is True
    assert successful(tmp_path, "sources", "add", "mine")["trusted"] is True
    untrusted = successful(tmp_path, "sources", "untrust", "mine")
    assert untrusted["trusted"] is False
    assert successful(tmp_path, "sources", "list") == {"stores": [untrusted]}


def test_alias_resolves_to_the_existing_workspace_store(tmp_path: Path, backend) -> None:
    requested = "csp+https://github.com/Alice/Crafts"
    canonical = parse_store_input(STORE)
    backend.store_resolver.resolve.side_effect = lambda _: SimpleNamespace(store_uri=canonical)

    source = successful(tmp_path, "sources", "add", requested, "--alias", "team", "--trusted")
    destination = successful(tmp_path, "destinations", "add", STORE)

    assert source["uri"] == STORE
    assert destination == {**source, "destination": True}
    updated = successful(tmp_path, "sources", "untrust", requested)
    assert updated == {**destination, "trusted": False}
    assert successful(tmp_path, "list") == {"stores": [updated]}


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/alice/crafts",
        "https://github.com/alice/crafts/",
        "https://github.com/alice/crafts.git",
        "HTTPS://GitHub.com/alice/crafts",
    ],
)
def test_plain_https_url_adds_the_csp_https_store(tmp_path: Path, url: str) -> None:
    source = successful(tmp_path, "sources", "add", url)

    assert source["uri"] == STORE


@pytest.mark.parametrize(
    ("url", "store"),
    [
        ("https://store.example/catalog.git", "csp+https://store.example/catalog.git"),
        ("https://store.example/alice/crafts/", "csp+https://store.example/alice/crafts"),
        ("https://store.example/", "csp+https://store.example/"),
        ("https://github.com/", "csp+https://github.com/"),
    ],
)
def test_https_url_keeps_the_path_identity_outside_a_github_clone_url(url: str, store: str) -> None:
    assert resolve_store_uri(url, []) == StoreUri(store)


def test_source_and_destination_memberships_are_independent(tmp_path: Path) -> None:
    source = successful(tmp_path, "sources", "add", TEAM, "--alias", "team", "--trusted")
    assert source["trusted"] is True
    assert source["destination"] is False
    successful(tmp_path, "destinations", "add", "team")
    successful(tmp_path, "destinations", "set-default", "team")
    removed = successful(tmp_path, "sources", "remove", "team")
    assert removed["source"] is False
    assert removed["trusted"] is False
    assert removed["destination"] is True
    assert removed["default_destination"] is True
    assert successful(tmp_path, "sources", "list") == {"stores": []}
    assert successful(tmp_path, "destinations", "list") == {"stores": [removed]}
    assert successful(tmp_path, "list") == {"stores": [removed]}


def test_multiple_destinations_have_one_explicit_default(tmp_path: Path) -> None:
    first = successful(tmp_path, "destinations", "add", STORE, "--alias", "mine")
    second = successful(tmp_path, "destinations", "add", TEAM, "--alias", "team")
    assert first["default_destination"] is False
    assert second["default_destination"] is False
    successful(tmp_path, "destinations", "set-default", "mine")
    successful(tmp_path, "destinations", "set-default", "team")
    destinations = successful(tmp_path, "destinations", "list")["stores"]
    assert len(destinations) == 2
    assert [entry["uri"] for entry in destinations if entry["default_destination"]] == [TEAM]
    successful(tmp_path, "sources", "add", "team", "--trusted")
    removed = successful(tmp_path, "destinations", "remove", "team")
    assert removed["destination"] is False
    assert removed["default_destination"] is False
    assert removed["source"] is True
    assert removed["trusted"] is True
    assert successful(tmp_path, "destinations", "list")["stores"] == [first]


def test_source_removal_preserves_files_and_other_exact_store_identities(tmp_path: Path) -> None:
    successful(tmp_path, "sources", "add", "csp+GH+custom://Case/Repo", "--alias", "upper", "--trusted")
    other = successful(tmp_path, "destinations", "add", "csp+gh+custom://case/repo", "--alias", "lower")
    local = tmp_path / "stores" / "existing-clone" / "unpublished.txt"
    local.parent.mkdir(parents=True)
    local.write_text("Unpublished work\n")
    removed = successful(tmp_path, "sources", "remove", "csp+GH+CUSTOM://Case/Repo")
    assert removed["uri"] == "csp+gh+custom://Case/Repo"
    assert removed["source"] is False
    assert removed["trusted"] is False
    assert successful(tmp_path, "sources", "list") == {"stores": []}
    assert successful(tmp_path, "destinations", "list") == {"stores": [other]}
    assert successful(tmp_path, "list") == {"stores": [other, removed]}
    assert local.read_text() == "Unpublished work\n"


def test_file_uri_aliases_share_one_registration(tmp_path: Path) -> None:
    target = "csp+" + (tmp_path / "some store").as_uri()
    successful(tmp_path, "destinations", "add", target, "--alias", "files")
    equivalent = target.replace("csp+file:///", "csp+FILE://localhost/")
    selected = successful(tmp_path, "sources", "add", equivalent, "--trusted")
    assert selected["uri"] == target
    assert selected["alias"] == "files"
    assert successful(tmp_path, "list") == {"stores": [selected]}
    removed = successful(tmp_path, "sources", "remove", equivalent)
    assert removed["uri"] == target
    assert removed["destination"] is True
    assert successful(tmp_path, "destinations", "list") == {"stores": [removed]}


def test_file_uri_without_authority_uses_sdk_identity(tmp_path: Path) -> None:
    folder = tmp_path / "crafts"
    target = f"csp+file:{folder}"
    registered = successful(tmp_path, "sources", "add", target, "--alias", "files")
    assert registered["uri"] == ("csp+" + folder.as_uri())
    assert successful(tmp_path, "sources", "trust", target)["trusted"] is True
    removed = successful(tmp_path, "sources", "remove", f"csp+FILE:{folder}")
    assert removed["uri"] == ("csp+" + folder.as_uri())
    assert removed["source"] is False
    assert removed["trusted"] is False


def test_policy_updates_leave_the_entry_without_memberships(tmp_path: Path) -> None:
    provider = StoresFileSystemProvider(tmp_path / "vault" / "config")
    register_destination(provider, StoreRegistration(parse_store_input("alice/crafts"), alias="mine"))
    successful(tmp_path, "sources", "add", "mine", "--trusted")
    successful(tmp_path, "destinations", "add", "mine")
    successful(tmp_path, "destinations", "set-default", "mine")
    successful(tmp_path, "sources", "remove", "mine")
    successful(tmp_path, "destinations", "remove", "mine")
    saved = yaml.safe_load((config_file(tmp_path, "stores.yml")).read_text())["stores"][STORE]
    assert saved["source"] is False
    assert saved["trusted"] is False
    assert saved["destination"] is False
    assert saved["default_destination"] is False
    assert provider.registrations() == (StoreRegistration(parse_store_input("alice/crafts"), alias="mine"),)


@pytest.mark.parametrize(
    ("group", "command"),
    [
        ("destinations", ("sources", "trust")),
        ("destinations", ("sources", "untrust")),
        ("sources", ("destinations", "set-default")),
        ("destinations", ("sources", "remove")),
        ("sources", ("destinations", "remove")),
    ],
)
def test_membership_required_before_configuration(tmp_path: Path, group: str, command: tuple[str, ...]) -> None:
    successful(tmp_path, group, "add", STORE, "--alias", "mine")
    path = config_file(tmp_path, "stores.yml")
    before = path.read_bytes()
    result = invoke(tmp_path, *command, "mine")
    assert result.exit_code == 1
    assert "Unknown" in json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert path.read_bytes() == before


@pytest.mark.parametrize("target", ["missing", "alice/crafts", "csp+https://", "not a uri://value"])
def test_invalid_or_unknown_targets_do_not_create_registry(tmp_path: Path, target: str) -> None:
    result = invoke(tmp_path, "sources", "add", target)
    assert result.exit_code == 1
    assert not (tmp_path / "vault" / "config" / "stores.yml").exists()


def test_alias_collision_and_invalid_alias_preserve_existing_bytes(tmp_path: Path) -> None:
    successful(tmp_path, "sources", "add", STORE, "--alias", "mine", "--trusted")
    path = config_file(tmp_path, "stores.yml")
    before = path.read_bytes()
    for alias in ("mine", "bad/alias", " "):
        assert invoke(tmp_path, "destinations", "add", TEAM, "--alias", alias).exit_code == 1
        assert path.read_bytes() == before
    renamed = successful(tmp_path, "sources", "add", "mine", "--alias", "personal")
    assert renamed["trusted"] is True
    assert successful(tmp_path, "sources", "list") == {"stores": [renamed]}


@pytest.mark.parametrize("raw", ["[broken]\n", "stores: [broken]\n", "stores: {bad: [\n"])
@pytest.mark.parametrize(
    "command",
    [("list",), ("sources", "add", TEAM), ("destinations", "add", TEAM), ("sources", "remove", STORE)],
)
def test_corrupt_registry_fails_without_replacing_bytes(tmp_path: Path, raw: str, command: tuple[str, ...]) -> None:
    path = config_file(tmp_path, "stores.yml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw)
    result = invoke(tmp_path, *command)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert path.read_text() == raw


def test_failed_write_preserves_registry_and_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    successful(tmp_path, "sources", "add", STORE)
    path = config_file(tmp_path, "stores.yml")
    before = path.read_bytes()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(StoresFileSystemProvider, "_save", fail)
    result = invoke(tmp_path, "sources", "add", STORE, "--trusted")
    assert result.exit_code == 1
    assert "disk full" in json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert path.read_bytes() == before


@pytest.mark.parametrize("command", [(), ("sources",), ("destinations",), ("sources", "add"), ("destinations", "add")])
def test_help_does_not_write_registry(tmp_path: Path, command: tuple[str, ...]) -> None:
    result = invoke(tmp_path, *command, "--help")
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "vault" / "config" / "stores.yml").exists()


@pytest.mark.parametrize(("command", "expected"), HELP_COMMANDS)
@pytest.mark.parametrize("markup", [None, "rich"])
def test_store_help_follows_workflow_order(
    tmp_path: Path, command: tuple[str, ...], expected: list[str], markup
) -> None:
    cli = typer.main.get_command(app)
    with click.Context(cli) as ctx:
        group = cli.get_command(ctx, "store")
    for name in command:
        with click.Context(group) as ctx:
            group = group.get_command(ctx, name)
    group.rich_markup_mode = markup
    result = ClickRunner().invoke(cli, ["--workspace", str(tmp_path), "store", *command, "--help"])
    assert result.exit_code == 0, result.output
    with click.Context(group) as ctx:
        names = "|".join(re.escape(name) for name in group.list_commands(ctx))
    assert re.findall(rf"^\s*(?:│\s*)?({names})\s{{2,}}", result.stdout, re.MULTILINE) == expected
    assert not (tmp_path / "vault").exists()


def test_generated_store_references_follow_terminal_help_order() -> None:
    pages = build_cli_reference_pages()
    for command, expected in HELP_COMMANDS:
        prefix = " ".join(("csp", "store", *command))
        heading = "#" * (len(command) + 2)
        assert re.findall(rf"^{heading} `{prefix} ([^`]+)`$", pages["store.md"], re.MULTILINE) == expected
    config_commands = re.findall(r"^## `csp config ([^`]+)`$", pages["config.md"], re.MULTILINE)
    assert config_commands == sorted(config_commands)


def test_store_help_includes_commands_without_an_explicit_order() -> None:
    from csp.commands.store_configuration_cmd import StoreGroup

    group = StoreGroup(name="store", commands={"extra": click.Command("extra"), "list": click.Command("list")})
    result = ClickRunner().invoke(group, ["--help"])
    assert result.exit_code == 0, result.output
    assert re.findall(r"^[ \t]*(?:│[ \t]*)?(list|extra)(?:[ \t]{2,}|$)", result.stdout, re.MULTILINE) == [
        "list",
        "extra",
    ]


def test_remove_entry_deletes_an_inactive_entry_and_keeps_others(tmp_path: Path) -> None:
    successful(tmp_path, "sources", "add", STORE, "--alias", "mine")
    successful(tmp_path, "sources", "add", TEAM, "--alias", "team")
    successful(tmp_path, "sources", "remove", "mine")
    deleted = successful(tmp_path, "remove", "mine")
    assert deleted["uri"] == STORE
    remaining = successful(tmp_path, "list")["stores"]
    assert [store["uri"] for store in remaining] == [TEAM]
    persisted = yaml.safe_load(config_file(tmp_path, "stores.yml").read_text())
    assert list(persisted["stores"]) == [TEAM]


def test_remove_entry_refuses_an_active_store_without_force(tmp_path: Path) -> None:
    successful(tmp_path, "sources", "add", STORE, "--alias", "mine")
    successful(tmp_path, "destinations", "add", STORE)
    result = invoke(tmp_path, "remove", "mine")
    assert result.exit_code == 1
    assert "still a source and destination" in result.output + result.stderr
    assert [store["uri"] for store in successful(tmp_path, "list")["stores"]] == [STORE]
    successful(tmp_path, "remove", "mine", "--force")
    assert successful(tmp_path, "list") == {"stores": []}


def test_remove_entry_rejects_an_unknown_store(tmp_path: Path) -> None:
    result = invoke(tmp_path, "remove", "nope")
    assert result.exit_code == 1


def test_add_saves_a_bare_entry_without_membership(tmp_path: Path) -> None:
    result = successful(tmp_path, "add", STORE, "--alias", "mine")
    assert result == {
        "uri": STORE,
        "alias": "mine",
        "source": False,
        "trusted": False,
        "destination": False,
        "default_destination": False,
    }
    assert successful(tmp_path, "sources", "list") == {"stores": []}
    assert successful(tmp_path, "list") == {"stores": [result]}


def test_add_keeps_existing_membership(tmp_path: Path) -> None:
    successful(tmp_path, "sources", "add", STORE, "--trusted")
    result = successful(tmp_path, "add", STORE, "--alias", "mine")
    assert result["source"] is True
    assert result["trusted"] is True
    assert result["alias"] == "mine"
