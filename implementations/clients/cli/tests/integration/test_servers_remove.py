"""Removing backend registrations without touching other entries or stores."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from csp_sdk.model.identity import StoreUri
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.workflow.server_configuration import remove_server
from csp.workspace.providers.servers_fs import ServersFileSystemProvider
from tests.config_helpers import config_file, write_config

runner = CliRunner()
ENTRY = {"command": ["unavailable"]}
SERVERS = {
    "team": ENTRY | {"uri_prefixes": ["csp+https://github.com/team/"]},
    "other": ENTRY | {"uri_prefixes": ["csp+https://github.com/other/"]},
}
TEAM_STORE = "csp+https://github.com/team/crafts"


def invoke(root: Path, *args: str):
    return runner.invoke(app, ["--workspace", str(root), "--output", "json", *args])


def configure(root: Path, servers: dict = SERVERS, stores: dict | None = None) -> None:
    write_config(root, "servers.yml", yaml.safe_dump({"schema_version": 1, "servers": servers}, sort_keys=False))
    if stores is not None:
        write_config(root, "stores.yml", yaml.safe_dump({"schema_version": 4, "stores": stores}, sort_keys=False))


def persisted(root: Path) -> list[str]:
    return list(yaml.safe_load(config_file(root, "servers.yml").read_text())["servers"])


def test_remove_deletes_only_the_named_entry(tmp_path: Path) -> None:
    configure(tmp_path)
    result = invoke(tmp_path, "servers", "remove", "other")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["removed"] is True
    assert persisted(tmp_path) == ["team"]


def test_remove_rejects_an_unknown_name_without_rewriting(tmp_path: Path) -> None:
    configure(tmp_path)
    before = config_file(tmp_path, "servers.yml").read_text()
    assert invoke(tmp_path, "servers", "remove", "nope").exit_code == 1
    assert config_file(tmp_path, "servers.yml").read_text() == before


def test_remove_refuses_an_active_store_and_force_overrides(tmp_path: Path) -> None:
    configure(tmp_path, stores={TEAM_STORE: {"source": True}})
    refused = invoke(tmp_path, "servers", "remove", "team")
    assert refused.exit_code == 1
    assert TEAM_STORE in refused.output + refused.stderr
    assert "sources remove" in refused.output + refused.stderr
    assert persisted(tmp_path) == ["team", "other"]
    assert invoke(tmp_path, "servers", "remove", "team", "--force").exit_code == 0
    assert persisted(tmp_path) == ["other"]


def test_remove_ignores_stores_that_are_not_sources_or_destinations(tmp_path: Path) -> None:
    configure(tmp_path, stores={TEAM_STORE: {"alias": "team"}})
    assert invoke(tmp_path, "servers", "remove", "team").exit_code == 0
    assert persisted(tmp_path) == ["other"]


def test_remove_ignores_active_stores_served_by_another_entry(tmp_path: Path) -> None:
    configure(tmp_path, stores={"csp+https://github.com/other/crafts": {"destination": True}})
    assert invoke(tmp_path, "servers", "remove", "team").exit_code == 0
    assert persisted(tmp_path) == ["other"]


def test_forced_removal_never_reads_the_store_registry(tmp_path: Path) -> None:
    configure(tmp_path)
    provider = ServersFileSystemProvider(config_file(tmp_path, "servers.yml").parent)

    def unreadable() -> list[StoreRegistration]:
        raise AssertionError("a forced removal must not read stores.yml")

    remove_server(provider, "team", unreadable, is_draft_store=lambda uri: False, force=True)
    assert persisted(tmp_path) == ["other"]


def test_remove_allows_the_file_registration_while_the_draft_store_is_active(draft_workspace: Path) -> None:
    draft = StoreUri("csp+" + (draft_workspace / "vault" / "data" / "drafts" / "store").resolve().as_uri())
    file_entry = {
        "command": ["csp-backend-file", "serve", "--stdio", "--root", "/srv"],
        "uri_prefixes": ["csp+file://"],
    }
    configure(draft_workspace, {"file": file_entry, "other": SERVERS["other"]}, {str(draft): {"source": True}})
    result = invoke(draft_workspace, "servers", "remove", "file")
    assert result.exit_code == 0, result.output
    assert persisted(draft_workspace) == ["other"]


def test_remove_refuses_the_file_registration_while_another_file_store_is_active(draft_workspace: Path) -> None:
    file_entry = {
        "command": ["csp-backend-file", "serve", "--stdio", "--root", "/srv"],
        "uri_prefixes": ["csp+file://"],
    }
    other = "csp+file:///srv/team"
    configure(draft_workspace, {"file": file_entry}, {other: {"destination": True}})
    result = invoke(draft_workspace, "servers", "remove", "file")
    assert result.exit_code == 1
    assert other in result.output + result.stderr
    assert persisted(draft_workspace) == ["file"]
