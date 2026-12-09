"""Workspace and plugin setup, including the installed CLI's read-only boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.workflow.init import check_plugin, check_workspace, run_workspace_init
from csp.workspace import Workspace


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {str(path.relative_to(root)): path.read_bytes() if path.is_file() else None for path in root.rglob("*")}


@pytest.mark.parametrize("args", [["workspace", "--check"], ["plugin", "--check"], ["plugin"]])
@pytest.mark.parametrize(
    "identity", [[], ["--user-uri", "local/test"], ["--user-uri", "local/one", "--user-uri=local/two"]]
)
def test_real_entrypoint_preserves_a_missing_workspace(tmp_path, args, identity):
    workspace = tmp_path / "missing"
    config = tmp_path / "claude"
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "CSP_WORKSPACE": str(workspace), "CLAUDE_CONFIG_DIR": str(config)}
    result = subprocess.run(
        [sys.executable, "-m", "csp.cli", *identity, "--debug", "--output", "json", "init", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    if "--check" in args:
        assert report["ready"] is False
        assert "vault" in {finding["id"] for finding in report["findings"]}
    else:
        assert report["success"] is False
        assert report["steps"][0]["step"] == "workspace-check"
    assert not workspace.exists()
    assert not config.exists()
    assert not list(home.iterdir())


def test_workspace_check_is_ready_after_local_initialization(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / "workspace")
    assert run_workspace_init(ws).success
    before = _snapshot(ws.root)

    def forbidden(*args, **kwargs):
        pytest.fail("a readiness check attempted an external operation")

    monkeypatch.setattr("csp.workflow.init.connect_backends", forbidden)
    monkeypatch.setattr("csp.workspace.identity.Identity.resolve", forbidden)
    monkeypatch.setattr("csp.workspace.providers.draft_store_fs.DraftStoreFileSystemProvider.prepare", forbidden)
    report = check_workspace(ws)
    result = CliRunner().invoke(app, ["--workspace", str(ws.root), "--output", "json", "init", "workspace", "--check"])

    assert report.ready, report.findings
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ready": True, "findings": []}
    assert _snapshot(ws.root) == before
    assert not ws.claude_settings.exists()


@pytest.mark.parametrize("broken", ["draft-store", "config", "stores", "servers"])
def test_workspace_check_reports_invalid_local_setup_without_repairing_it(monkeypatch, tmp_path, broken):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / "workspace")
    assert run_workspace_init(ws).success
    if broken == "draft-store":
        metadata = ws.draft_store_fs_provider().path() / ".csp_store" / "csp_store.json"
        metadata.unlink()
    elif broken == "config":
        ws.config_fs_provider().path.write_text("plugin: [\n")
    elif broken == "stores":
        ws.vault.stores_yml.parent.mkdir(parents=True, exist_ok=True)
        ws.vault.stores_yml.write_text("stores: [\n")
    else:
        ws.servers_fs_provider().path.write_text("servers: [\n")
    before = _snapshot(ws.root)

    report = check_workspace(ws)

    assert not report.ready
    expected = {"draft-store": "draft-store", "config": "config", "stores": "stores.yml", "servers": "servers.yml"}
    assert expected[broken] in {finding.id for finding in report.findings}
    assert _snapshot(ws.root) == before


def test_workspace_check_does_not_migrate_a_legacy_registry(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / "workspace")
    assert run_workspace_init(ws).success
    ws.vault.stores_yml.parent.mkdir(parents=True, exist_ok=True)
    ws.vault.stores_yml.write_text("stores: {}\n")
    before = _snapshot(ws.root)

    assert check_workspace(ws).ready

    assert _snapshot(ws.root) == before


def test_workspace_check_rejects_a_file_in_place_of_a_required_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / "workspace")
    assert run_workspace_init(ws).success
    path = ws.analytics_dir
    path.rename(path.with_name(path.name + ".saved"))
    path.write_bytes(b"not a directory")
    before = _snapshot(ws.root)

    assert not check_workspace(ws).ready
    assert _snapshot(ws.root) == before


def test_plugin_setup_requires_a_workspace_without_creating_one(tmp_path):
    ws = Workspace(root=tmp_path / "workspace")
    result = CliRunner().invoke(app, ["--workspace", str(ws.root), "--output", "json", "init", "plugin"])

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["success"] is False
    assert not ws.root.exists()
    assert not ws.claude_settings.exists()


def test_plugin_setup_preserves_workspace_and_uses_selected_host_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "selected-claude"))
    ws = Workspace(root=tmp_path / "workspace")
    assert run_workspace_init(ws).success
    before = _snapshot(ws.root)

    result = CliRunner().invoke(app, ["--workspace", str(ws.root), "--output", "json", "init", "plugin"])

    assert result.exit_code == 0, result.output
    assert ws.claude_settings.exists()
    assert not (tmp_path / ".claude").exists()
    assert _snapshot(ws.root) == before
    settings = json.loads(ws.claude_settings.read_text())
    settings["plugins"] = ["csp"]
    ws.claude_settings.write_text(json.dumps(settings))
    settings_before = ws.claude_settings.read_bytes()
    assert check_plugin(ws).ready
    assert ws.claude_settings.read_bytes() == settings_before
    assert _snapshot(ws.root) == before


@pytest.mark.parametrize("args", [["init", "workspace", "--check"], ["init", "plugin"]])
def test_embedded_invocation_with_debug_preserves_a_missing_workspace(monkeypatch, tmp_path, args):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    workspace = tmp_path / "missing"

    CliRunner().invoke(app, ["--workspace", str(workspace), "--debug", "--output", "json", *args])

    assert not workspace.exists()


def test_a_draft_written_during_the_check_does_not_make_the_workspace_unready(monkeypatch, tmp_path):
    from csp_sdk.toolbox.file_store import FileStoreReader

    ws = Workspace(root=tmp_path / "workspace")
    assert run_workspace_init(ws).success
    store_metadata = FileStoreReader.store_metadata

    def write_during_check(self):
        result = store_metadata(self)
        crafts = ws.draft_store_fs_provider().path() / ".csp_store" / "crafts"
        crafts.mkdir(exist_ok=True)
        (crafts / "new-draft").mkdir()
        return result

    monkeypatch.setattr(FileStoreReader, "store_metadata", write_during_check)

    assert check_workspace(ws).ready


def test_check_rejects_an_identity_change_before_writes(tmp_path):
    ws = Workspace(root=tmp_path / "workspace")
    result = CliRunner().invoke(
        app, ["--workspace", str(ws.root), "init", "workspace", "--check", "--draft-user-uri", "github.com/alice"]
    )
    assert result.exit_code == 2
    assert "cannot be combined" in result.output
    assert not ws.root.exists()
