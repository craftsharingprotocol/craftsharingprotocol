"""Unit tests for csp init service functions."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from csp.formats.auditors import AuditorRequest
from csp.formats.store import StoreRegistration
from csp.providers.auditor_process import SubprocessAuditorRunner
from csp.providers.protocols import AuditorExecutionError
from csp.workflow.auditors import run_pipeline
from csp.workflow.init import run_plugin_init, run_workspace_init
from csp.workspace import Workspace

# ---------------------------------------------------------------------------
# run_workspace_init (monkeypatched)
# ---------------------------------------------------------------------------


class TestRunWorkspaceInit:
    def test_initializes_local_workspace_without_remote_store(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")

        result = run_workspace_init(ws)

        assert result.success is True, result.steps
        assert "migrate" not in [step.step for step in result.steps]
        assert not (ws.vault.root / ".git").exists()
        assert not (ws.vault.root / "crafts").exists()
        assert ws.analytics_dir.is_dir()
        assert ws.vault.stores_fs_provider().registrations() == ()
        from csp import __version__

        assert ws.version_fs_provider().read() == __version__
        assert not (ws.root / "csp-store").exists()
        assert not (ws.vault.root / "declined_imports.yml").exists()
        assert not ws.claude_settings.exists()
        assert {step.step for step in result.steps}.isdisjoint({"workspace-permissions", "migrate"})

    @pytest.mark.parametrize("plugin", [False, True])
    def test_repeat_initialization_preserves_existing_files(self, monkeypatch, tmp_path: Path, plugin):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        assert run_workspace_init(ws).success
        notes = ws.vault.root / "notes.txt"
        notes.write_bytes(b"pending work\n")
        config = ws.config_fs_provider().path
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            "# existing configuration\ntelemetry: {enabled: false}\n"
            f"draft_store:\n  user_uri: {ws.identity.draft()}\n"
        )
        ws.vault.stores_yml.parent.mkdir(parents=True, exist_ok=True)
        ws.vault.stores_yml.write_bytes(b"# existing registry\nstores: {}\n")
        existing_files = {path: path.read_bytes() for path in (notes, config, ws.vault.stores_yml)}

        result = run_workspace_init(ws)
        if result.success and plugin:
            result = run_plugin_init(ws)

        assert result.success, result.steps
        assert {path: path.read_bytes() for path in existing_files} == existing_files

    @pytest.mark.parametrize("plugin", [False, True])
    def test_invalid_config_fails_before_workspace_or_plugin_writes(self, monkeypatch, tmp_path: Path, plugin):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        ws.root.mkdir()
        config = ws.config_fs_provider().path
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_bytes(b"plugin: [\n")

        result = run_workspace_init(ws)
        if result.success and plugin:
            result = run_plugin_init(ws)

        assert not result.success
        assert len(result.steps) == 1
        assert result.steps[0].step == "configs"
        assert result.steps[0].error
        assert config.read_bytes() == b"plugin: [\n"
        assert [path for path in ws.root.rglob("*") if path.is_file()] == [config]
        assert not ws.claude_settings.exists()

    @pytest.mark.parametrize("content", [b"broken: [", b"schema_version: 1\ndeclined-imports: {}\n"])
    def test_preserves_legacy_import_decisions(self, monkeypatch, tmp_path: Path, content: bytes) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        path = ws.vault.root / "declined_imports.yml"
        path.parent.mkdir(parents=True)
        path.write_bytes(content)

        assert run_workspace_init(ws).success is True
        assert run_workspace_init(ws).success is True
        assert path.read_bytes() == content

    def test_preserves_configured_destinations(self, monkeypatch, tmp_path: Path) -> None:
        from csp_sdk.model.identity import StoreUri as ProtocolStoreUri

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        selected = StoreRegistration(
            ProtocolStoreUri("csp+https://github.com/acme/crafts"),
            alias="team",
            destination=True,
            default_destination=True,
        )
        with ws.mutate_stores() as provider:
            provider.configure(selected)

        assert run_workspace_init(ws).success is True
        assert run_workspace_init(ws).success is True
        assert ws.vault.stores_fs_provider().registrations() == (selected,)

    def test_retains_sdk_failure_from_draft_creation(self, monkeypatch, tmp_path: Path) -> None:
        from csp_sdk.errors import Resource, UnavailableError, document

        error = UnavailableError("draft store unavailable", retry_after=30, resource=Resource(kind="store"))
        cause = OSError("underlying failure")
        error.__cause__ = cause

        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setattr("csp.workflow.init.create_draft_store", fail)
        result = run_workspace_init(Workspace(root=tmp_path / ".csp"))

        assert not result.success
        assert result.steps[-1].error is error
        assert result.steps[-1].error.__cause__ is cause
        assert result.model_dump(mode="json")["steps"][-1]["error"] == document(error)

    def test_grants_workspace_permissions(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")

        assert run_workspace_init(ws).success is True
        assert run_plugin_init(ws).success is True
        settings = json.loads(ws.claude_settings.read_text())
        permissions = settings["permissions"]["allow"]
        assert "Read(~/.csp/**)" in permissions
        assert "Edit(~/.csp/**)" in permissions


class TestRunPluginInit:
    @pytest.mark.parametrize("explicit_config_dir", [False, True])
    def test_configures_only_selected_claude_settings(self, monkeypatch, tmp_path, explicit_config_dir):
        from csp.workflow.health import run_plugin_checks

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        chosen = tmp_path / "selected-claude"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(chosen if not explicit_config_dir else tmp_path / "other-claude"))
        ws = Workspace(root=tmp_path / "custom-workspace", claude_config_dir=chosen if explicit_config_dir else None)
        assert run_workspace_init(ws).success
        pending = ws.vault.root / "pending.txt"
        pending.write_bytes(b"pending\n")
        before = {p: p.read_bytes() for p in ws.root.rglob("*") if p.is_file()}
        paths = set(ws.root.rglob("*"))

        def forbidden(*args, **kwargs):
            raise AssertionError("plugin setup must not initialize workspace or contact backends")

        monkeypatch.setattr("csp.workflow.init.connect_backends", forbidden)
        monkeypatch.setattr(subprocess, "run", forbidden)
        result = run_plugin_init(ws)
        assert result.success, result.steps
        settings_bytes = ws.claude_settings.read_bytes()
        assert ws.claude_settings == chosen / "settings.json"
        assert run_plugin_init(ws).success
        assert ws.claude_settings.read_bytes() == settings_bytes
        assert {p: p.read_bytes() for p in before} == before
        assert set(ws.root.rglob("*")) == paths
        assert not (tmp_path / ".claude").exists()
        assert not (tmp_path / "other-claude").exists()
        run_plugin_checks(ws)
        assert ws.claude_settings.read_bytes() == settings_bytes
        assert {p: p.read_bytes() for p in before} == before
        assert set(ws.root.rglob("*")) == paths

    @pytest.mark.parametrize("invalid_config", [False, True])
    def test_refuses_uninitialized_workspace_without_writes(self, monkeypatch, tmp_path, invalid_config):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        if invalid_config:
            ws.root.mkdir()
            ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
            ws.config_fs_provider().path.write_text("plugin: [")
        before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        paths = set(tmp_path.rglob("*"))
        result = run_plugin_init(ws)
        assert not result.success
        assert result.steps[0].step == "workspace-check"
        assert result.steps[0].error
        assert {p: p.read_bytes() for p in before} == before
        assert set(tmp_path.rglob("*")) == paths

    def test_malformed_settings_are_preserved_with_actionable_failure(self, monkeypatch, tmp_path):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        assert run_workspace_init(ws).success
        ws.claude_settings.parent.mkdir()
        ws.claude_settings.write_text('{"permissions": {"allow": 1}}')
        before = ws.claude_settings.read_bytes()
        result = run_plugin_init(ws)
        assert not result.success
        assert result.steps[0].step == "workspace-permissions"
        assert "permissions.allow must be a string array" in str(result.steps[0].error)
        assert ws.claude_settings.read_bytes() == before
        assert result.model_dump(mode="json")["steps"][0]["error"]

    def test_configuring_permissions_replaces_an_earlier_decline(self, monkeypatch, tmp_path):
        from csp.workflow.config import set_value
        from csp.workflow.health import run_plugin_checks

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        assert run_workspace_init(ws).success
        set_value(ws, "plugin.workspace_permissions.enabled", "false")

        assert run_plugin_init(ws).success
        assert "Read(~/.csp/**)" in json.loads(ws.claude_settings.read_text())["permissions"]["allow"]

        # Permissions lost after that are reported again.
        ws.claude_settings.write_text("{}")
        assert "workspace-permissions" in {finding.id for finding in run_plugin_checks(ws)}

    def test_does_not_choose_missing_draft_identity(self, monkeypatch, tmp_path):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        assert run_workspace_init(ws).success
        config = ws.config_fs_provider().path
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("plugin: {}\n")
        before = {p: p.read_bytes() for p in ws.root.rglob("*") if p.is_file()}
        result = run_plugin_init(ws)
        assert not result.success
        assert "draft-identity" in str(result.steps[0].error)
        assert {p: p.read_bytes() for p in before} == before
        assert not ws.claude_settings.exists()

    def test_plugin_check_does_not_initialize_missing_workspace(self, monkeypatch, tmp_path):
        from csp.workflow.health import run_plugin_checks

        monkeypatch.setattr("csp.workflow.health.resolve_plugin_root", lambda *args: None)
        ws = Workspace(root=tmp_path / ".csp")
        before = set(tmp_path.rglob("*"))
        findings = run_plugin_checks(ws)
        assert {finding.id for finding in findings} == {"csp-plugin", "hook-enabled", "workspace-permissions"}
        assert set(tmp_path.rglob("*")) == before


class TestAuditorRegistryInit:
    def test_seeds_a_default_auditor_that_runs_from_the_installed_interpreter(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        assert run_workspace_init(ws).success
        registry = ws.auditors_fs_provider().load()
        assert list(registry.auditors) == ["security"]
        assert registry.auditors["security"].command == [sys.executable, "-m", "csp.workflow.security_auditor"]
        request = AuditorRequest(
            schema_version=1,
            craft_path=str(tmp_path / "missing"),
            revision="sha256:" + "a" * 64,
            files={"craft_manifest.json": {"sha256": "a" * 64, "executable": False}},
            destinations={},
        )
        with pytest.raises(AuditorExecutionError, match="not a directory"):
            run_pipeline(registry, ws.root, request, SubprocessAuditorRunner(), lambda: None)

    def test_repeat_init_keeps_an_edited_registry_and_restores_a_deleted_one(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        assert run_workspace_init(ws).success
        path = ws.auditors_fs_provider().path
        edited = "schema_version: 1\nauditors:\n  policy: {command: [bash, policy.sh], version: '2'}\n"
        path.write_text(edited)
        assert run_workspace_init(ws).success
        assert path.read_text() == edited
        path.unlink()
        assert run_workspace_init(ws).success
        assert list(ws.auditors_fs_provider().load().auditors) == ["security"]

    def test_an_invalid_registry_stops_init_and_is_kept(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        ws.root.mkdir()
        path = ws.auditors_fs_provider().path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("schema_version: 1\nauditors: {}\n")
        result = run_workspace_init(ws)
        assert not result.success
        assert (result.steps[-1].step, result.steps[-1].status) == ("auditors", "error")
        assert "invalid auditor registry" in str(result.steps[-1].error)
        assert path.read_text() == "schema_version: 1\nauditors: {}\n"
