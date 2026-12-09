"""Workspace access, conversion, backups, recovery, and adapter boundaries."""

from __future__ import annotations

import json
import multiprocessing
import os
import stat
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.workspace import Workspace
from csp.workspace.migrations import WorkspaceMigration
from csp.workspace.providers import workspace_upgrade_fs as upgrade
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider


def _version(root: Path, value: str = "1") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".workspace-version").write_text(value + "\n")


def _toml_migration(files):
    import yaml

    old = yaml.safe_load(files["vault/config/stores.yml"])
    assert old["stores"] == {"work": "example"}
    result = b'[registrations]\nwork = "example"\n'
    assert tomllib.loads(result.decode())["registrations"]["work"] == "example"
    return {"vault/config/stores.yml": None, "vault/config/stores.toml": result}


def _provider(root: Path, convert=_toml_migration):
    return upgrade.WorkspaceUpgradeFileSystemProvider(
        root,
        current_version=2,
        migrations={
            1: WorkspaceMigration(("vault/config/stores.yml", "vault/config/stores.toml"), convert, "Test conversion")
        },
    )


def _old_workspace(root: Path) -> bytes:
    _version(root)
    (root / "vault/config").mkdir(parents=True)
    content = b"stores:\n  work: example\n"
    (root / "vault/config/stores.yml").write_bytes(content)
    (root / "vault/config/stores.yml").chmod(0o640)
    return content


def test_baseline_is_initialized_without_rewriting_configuration(tmp_path):
    path = tmp_path / "vault/config/stores.yml"
    path.parent.mkdir(parents=True)
    content = b"# hand edited\nschema_version: 4\nstores: {}\n"
    path.write_bytes(content)
    (tmp_path / ".version").write_text("93.4.2")
    with Workspace(tmp_path).access():
        assert path.read_bytes() == content
        assert (tmp_path / ".workspace-version").read_text() == "1\n"
    with Workspace(tmp_path).access():
        assert not (tmp_path / ".backups").exists()
    assert (tmp_path / ".version").read_text() == "93.4.2"


@pytest.mark.parametrize("content", [b"schema_version: 2\nstores: {}", b"schema-version: 3\nstores: {}", b"- invalid"])
def test_baseline_refuses_unsupported_files_without_stamping(tmp_path, content):
    path = tmp_path / "vault/config/stores.yml"
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with pytest.raises(ValueError):
        with Workspace(tmp_path).access():
            pytest.fail("unsupported configuration reached normal access")
    assert path.read_bytes() == content
    assert not (tmp_path / ".workspace-version").exists()


@pytest.mark.parametrize("version", ["0", "-1", "true", "1.0.0", "2", "１２"])
def test_invalid_or_newer_version_refuses_configuration_loading(tmp_path, version):
    _version(tmp_path, version)
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get"])
    assert result.exit_code != 0
    assert "No work was started" in result.output
    assert not (tmp_path / "config.yml").exists()
    assert (tmp_path / ".workspace-version").read_text() == version + "\n"


def test_conversion_moves_files_and_keeps_private_exact_backup(tmp_path):
    original = _old_workspace(tmp_path)
    with pytest.raises(upgrade.WorkspaceVersionError, match="workspace upgrade --check"):
        with _provider(tmp_path).access():
            pytest.fail("an older workspace reached normal access")
    _provider(tmp_path).upgrade()
    with _provider(tmp_path).access():
        assert not (tmp_path / "vault/config/stores.yml").exists()
        converted = tomllib.loads((tmp_path / "vault/config/stores.toml").read_text())
        assert converted == {"registrations": {"work": "example"}}
        assert (tmp_path / ".workspace-version").read_text() == "2\n"
    backup = next((tmp_path / ".backups/workspace").iterdir())
    assert (backup / "0.before").read_bytes() == original
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert stat.S_IMODE((backup / "0.before").stat().st_mode) == 0o600
    assert not (tmp_path / ".workspace-upgrade").exists()


@pytest.mark.parametrize("failure", ["backup", "converter", "validation", "install"])
def test_failure_preserves_original_and_source_version(tmp_path, monkeypatch, failure):
    original = _old_workspace(tmp_path)
    provider = _provider(tmp_path)
    if failure in ("converter", "validation"):

        def reject(files):
            raise ValueError("cannot validate converted config")

        provider = _provider(tmp_path, reject)
    elif failure == "backup":
        write = upgrade._write

        def fail_backup(path, data, mode=0o600):
            if path.name.endswith(".before"):
                raise OSError("backup unavailable")
            write(path, data, mode)

        monkeypatch.setattr(upgrade, "_write", fail_backup)
    else:
        replace = provider._replace

        def fail_install(name, content, mode):
            if name.endswith(".toml") and content is not None:
                raise OSError("disk full")
            replace(name, content, mode)

        monkeypatch.setattr(provider, "_replace", fail_install)
    with pytest.raises((OSError, ValueError)):
        provider.upgrade()
    assert (tmp_path / "vault/config/stores.yml").read_bytes() == original
    assert stat.S_IMODE((tmp_path / "vault/config/stores.yml").stat().st_mode) == 0o640
    assert not (tmp_path / "vault/config/stores.toml").exists()
    assert (tmp_path / ".workspace-version").read_text() == "1\n"


@pytest.mark.parametrize("stage", ["partial_install", "before_stamp", "after_stamp"])
def test_crash_recovers_before_retry_or_normal_work(tmp_path, monkeypatch, stage):
    original = _old_workspace(tmp_path)
    provider = _provider(tmp_path)

    class Crash(BaseException):
        pass

    write = upgrade._write

    def crash_write(path, content, mode=0o600):
        if path == tmp_path / ".workspace-version":
            if stage == "after_stamp":
                write(path, content, mode)
            raise Crash()
        write(path, content, mode)

    if stage == "partial_install":
        replace = provider._replace

        def crash_replace(name, content, mode):
            replace(name, content, mode)
            if name.endswith(".yml"):
                raise Crash()

        monkeypatch.setattr(provider, "_replace", crash_replace)
    else:
        monkeypatch.setattr(upgrade, "_write", crash_write)
    with pytest.raises(Crash):
        provider.upgrade()
    assert (tmp_path / ".workspace-upgrade").exists()
    with pytest.raises(upgrade.WorkspaceVersionError, match="interrupted"):
        with provider.access():
            pytest.fail("an interrupted upgrade reached normal access")
    monkeypatch.setattr(upgrade, "_write", write)
    observed = []

    def fail_retry(files):
        observed.append(files["vault/config/stores.yml"])
        assert not (tmp_path / "vault/config/stores.toml").exists()
        raise ValueError("retry stopped")

    with pytest.raises(ValueError, match="retry stopped"):
        _provider(tmp_path, fail_retry).upgrade()
    assert observed == [original]
    assert (tmp_path / ".workspace-version").read_text() == "1\n"
    assert not (tmp_path / ".workspace-upgrade").exists()


def test_older_cli_cannot_recover_newer_pending_upgrade(tmp_path):
    original = _old_workspace(tmp_path)
    backup = tmp_path / ".backups/workspace" / ("a" * 32)
    backup.mkdir(parents=True)
    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "source_version": 1,
                "target_version": 2,
                "files": [{"path": "vault/config/stores.yml", "present": True, "mode": 0o600}],
            }
        )
    )
    (backup / "0.before").write_bytes(b"must not be restored")
    (tmp_path / ".workspace-upgrade").write_text(backup.name)
    with pytest.raises(ValueError, match="newer CSP CLI"):
        upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path).upgrade()
    assert (tmp_path / "vault/config/stores.yml").read_bytes() == original
    assert (tmp_path / ".workspace-upgrade").exists()


@pytest.mark.parametrize(
    "path",
    [
        "../outside",
        "/outside",
        "vault/./stores.yml",
        "vault/../config.yml",
        "vault/data/drafts/store/csp_store.json",
        "stores/csp_store.json",
        "fetched/revision",
    ],
)
def test_rejects_unsafe_or_backend_owned_migration_paths(tmp_path, path):
    _version(tmp_path)
    provider = upgrade.WorkspaceUpgradeFileSystemProvider(
        tmp_path, current_version=2, migrations={1: WorkspaceMigration((path,), lambda files: files, "Test conversion")}
    )
    with pytest.raises(ValueError):
        provider.upgrade()
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("link", ["vault", ".backups", ".workspace-version"])
def test_symlinks_never_escape_workspace(tmp_path, link):
    root, outside = tmp_path / "workspace", tmp_path / "outside"
    _old_workspace(root)
    if link in ("vault", ".backups"):
        outside.mkdir()
        if link == "vault":
            (root / "vault/config/stores.yml").unlink()
            (root / "vault/config").rmdir()
            (root / "vault").rmdir()
    else:
        outside.write_text("1\n")
        (root / link).unlink(missing_ok=True)
    (root / link).symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        _provider(root).upgrade()
    assert not (root / ".workspace-upgrade").exists()
    assert not outside.is_dir() or not list(outside.iterdir())


def test_missing_conversion_path_is_rejected_before_any_step(tmp_path):
    _version(tmp_path)
    provider = upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path, current_version=3, migrations={})
    with pytest.raises(ValueError, match="No workspace migration"):
        provider.upgrade()
    assert (tmp_path / ".workspace-version").read_text() == "1\n"
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("arguments", [["--help"], ["config", "--help"], ["--version"]])
def test_help_and_version_do_not_enter_workspace(tmp_path, arguments):
    _version(tmp_path, "99")
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), *arguments])
    assert result.exit_code == 0
    assert sorted(path.name for path in tmp_path.iterdir()) == [".workspace-version"]


def test_cli_refuses_until_explicit_upgrade_then_reads_converted_configuration(tmp_path, monkeypatch):
    _version(tmp_path)
    (tmp_path / "vault/config").mkdir(parents=True)
    (tmp_path / "vault/config/config.yml").write_text("old_telemetry: false\n")

    def convert(files):
        assert files["vault/config/config.yml"] == b"old_telemetry: false\n"
        return {"vault/config/config.yml": b"telemetry:\n  enabled: false\n"}

    monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
    monkeypatch.setattr(
        upgrade,
        "WORKSPACE_MIGRATIONS",
        {1: WorkspaceMigration(("vault/config/config.yml",), convert, "Test conversion")},
    )
    refused = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get", "telemetry.enabled"])
    assert refused.exit_code == 1
    assert "workspace upgrade --check" in refused.output
    assert (tmp_path / "vault/config/config.yml").read_text() == "old_telemetry: false\n"
    upgraded = CliRunner().invoke(app, ["--workspace", str(tmp_path), "workspace", "upgrade"])
    assert upgraded.exit_code == 0, upgraded.output
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get", "telemetry.enabled"])
    assert result.exit_code == 0, result.output
    assert "false" in result.output.lower()
    assert not CspConfigFileSystemProvider(tmp_path / "vault/config").load().telemetry.enabled
    assert (tmp_path / ".workspace-version").read_text() == "2\n"


def _reader(root, ready, release):
    with Workspace(Path(root)).access():
        ready.set()
        assert release.wait(10)


def test_upgrade_refuses_while_an_operation_holds_access_and_nested_access_reuses_lock(tmp_path):
    _old_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    reader = context.Process(target=_reader, args=(str(tmp_path), ready, release))
    reader.start()
    try:
        assert ready.wait(10)
        with pytest.raises(upgrade.WorkspaceVersionError, match="Another CSP operation is using this workspace"):
            _provider(tmp_path).upgrade()
        assert (tmp_path / ".workspace-version").read_text() == "1\n"
    finally:
        release.set()
        reader.join(10)
        if reader.is_alive():
            reader.kill()
    assert reader.exitcode == 0
    _provider(tmp_path).upgrade()
    with _provider(tmp_path).access():
        with _provider(tmp_path).access():
            assert (tmp_path / ".workspace-version").read_text() == "2\n"


@pytest.mark.parametrize("name", ["vault/config/config.yml", "vault/config/servers.yml", "vault/config/stores.yml"])
def test_empty_current_configuration_is_accepted(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    with Workspace(tmp_path).access():
        assert (tmp_path / ".workspace-version").read_text() == "1\n"
    assert path.read_bytes() == b""


def test_stale_pending_upgrade_cannot_restore_over_later_workspace(tmp_path):
    _old_workspace(tmp_path)
    backup = tmp_path / ".backups/workspace" / ("b" * 32)
    backup.mkdir(parents=True)
    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "source_version": 1,
                "target_version": 2,
                "files": [{"path": "vault/config/stores.yml", "present": True, "mode": 0o600}],
            }
        )
    )
    (backup / "0.before").write_bytes(b"stale")
    (tmp_path / ".workspace-upgrade").write_text(backup.name)
    (tmp_path / ".workspace-version").write_text("3\n")
    provider = upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path, current_version=3)
    with pytest.raises(ValueError, match="does not match"):
        provider.upgrade()
    assert (tmp_path / "vault/config/stores.yml").read_bytes() != b"stale"
    assert (tmp_path / ".workspace-version").read_text() == "3\n"


def test_fresh_workspace_starts_at_current_format_without_historical_steps(tmp_path):
    provider = upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path, current_version=2, migrations={})
    with provider.access():
        assert (tmp_path / ".workspace-version").read_text() == "2\n"
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("arguments", [["--help"], ["craft", "--help"], ["--version"]])
def test_installed_cli_help_does_not_create_workspace(tmp_path, arguments):
    root = tmp_path / "untouched"
    result = subprocess.run(
        [sys.executable, "-m", "csp.cli", "--workspace", str(root), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not root.exists()


def test_help_query_after_option_terminator_cannot_bypass_gate(tmp_path):
    _version(tmp_path, "99")
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "craft", "search", "--", "--help"])
    assert result.exit_code == 1
    assert "newer CSP CLI" in result.output


def test_cleanup_sync_failure_keeps_original_error_and_completed_version(tmp_path, monkeypatch):
    _old_workspace(tmp_path)
    sync = upgrade._sync

    def fail_final_sync(directory):
        if (tmp_path / ".workspace-version").read_text() == "2\n" and not (tmp_path / ".workspace-upgrade").exists():
            raise OSError("commit directory sync failed")
        sync(directory)

    monkeypatch.setattr(upgrade, "_sync", fail_final_sync)
    with pytest.raises(OSError, match="commit directory sync failed"):
        _provider(tmp_path).upgrade()
    assert (tmp_path / ".workspace-version").read_text() == "2\n"
    assert (tmp_path / "vault/config/stores.toml").exists()
    assert list((tmp_path / ".backups/workspace").iterdir())


def test_help_option_value_cannot_bypass_gate_for_mutation(tmp_path):
    _version(tmp_path, "99")
    result = CliRunner().invoke(
        app,
        [
            "--workspace",
            str(tmp_path),
            "craft",
            "declines",
            "add",
            "craft_4z3gq4mysx9j79mr9dby5grfgq",
            "--search",
            "--reason",
            "--help",
        ],
    )
    assert result.exit_code == 1
    assert "newer CSP CLI" in result.output
    assert not (tmp_path / "vault").exists()


def test_unstamped_existing_workspace_converts_from_the_baseline(tmp_path):
    data = tmp_path / "vault/data/mining/format.txt"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"format 1\n")
    calls = []

    def convert(files):
        calls.append(files["vault/data/mining/format.txt"])
        return {"vault/data/mining/format.txt": b"format 2\n"}

    provider = upgrade.WorkspaceUpgradeFileSystemProvider(
        tmp_path,
        current_version=2,
        migrations={1: WorkspaceMigration(("vault/data/mining/format.txt",), convert, "Test conversion")},
    )
    with pytest.raises(upgrade.WorkspaceVersionError, match="older"):
        with provider.access():
            pytest.fail("an unstamped older workspace reached normal access")
    assert not (tmp_path / ".workspace-version").exists()
    provider.upgrade()
    assert data.read_bytes() == b"format 2\n"
    assert calls == [b"format 1\n"]
    assert (tmp_path / ".workspace-version").read_text() == "2\n"


@pytest.mark.parametrize("state", ["newer", "interrupted", "older"])
def test_preserving_init_commands_refuse_incompatible_workspaces_without_writing(tmp_path, monkeypatch, state):
    _version(tmp_path, "99" if state == "newer" else "1")
    (tmp_path / "vault/config").mkdir(parents=True)
    (tmp_path / "vault/config/config.yml").write_text("telemetry: invalid\n")
    if state == "interrupted":
        _format_2(monkeypatch)
        _interrupted(tmp_path, stamp="1")
    if state == "older":
        monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
        monkeypatch.setattr(
            upgrade,
            "WORKSPACE_MIGRATIONS",
            {1: WorkspaceMigration(("vault/config/config.yml",), dict, "Test conversion")},
        )
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    for arguments in (["init", "workspace", "--check"], ["init", "plugin"]):
        result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", "json", *arguments])
        assert result.exit_code == 1, result.output
        error = json.loads(result.output)["error"]
        assert (
            error["condition"]
            == {"newer": "newer_format", "interrupted": "interrupted_upgrade", "older": "older_format"}[state]
        )
        assert error["work_started"] is False
        assert "telemetry" not in error
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


def test_upgrade_check_lists_conversions_and_writes_nothing(tmp_path, monkeypatch):
    _version(tmp_path)
    monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
    monkeypatch.setattr(
        upgrade, "WORKSPACE_MIGRATIONS", {1: WorkspaceMigration(("vault/config/config.yml",), dict, "Test conversion")}
    )
    before = sorted(tmp_path.rglob("*"))
    result = CliRunner().invoke(
        app, ["--workspace", str(tmp_path), "--output", "json", "workspace", "upgrade", "--check"]
    )
    assert result.exit_code == 0, result.output
    root = str(tmp_path.resolve())
    assert json.loads(result.output) == {
        "workspace": root,
        "workspace_version": 1,
        "target_version": 2,
        "steps": [{"source": 1, "target": 2, "paths": ["vault/config/config.yml"], "description": "Test conversion"}],
        "interrupted": False,
        "backup_dir": f"{root}/.backups/workspace",
        "recovery": None,
        "applied": False,
        "after": "The workspace then records format 2. CSP CLIs that support only format 1 refuse it.",
        "apply_command": ["csp", "--workspace", root, "workspace", "upgrade"],
    }
    assert sorted(tmp_path.rglob("*")) == before


def test_upgrade_of_current_workspace_changes_nothing(tmp_path):
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "workspace", "upgrade"])
    assert result.exit_code == 0, result.output
    assert "is current" in result.output
    assert not (tmp_path / ".backups").exists()


def test_different_cli_versions_cannot_both_start_on_a_new_workspace(tmp_path, monkeypatch):
    write = upgrade._write

    def slow_stamp(path, data, mode=0o600):
        if path.name == ".workspace-version":
            time.sleep(0.2)
        write(path, data, mode)

    monkeypatch.setattr(upgrade, "_write", slow_stamp)
    start = threading.Barrier(2)
    admitted, refused = [], []

    def run(version):
        migrations = (
            {1: WorkspaceMigration(("vault/config/config.yml",), dict, "Test conversion")} if version == 2 else {}
        )
        provider = upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path, current_version=version, migrations=migrations)
        start.wait()
        try:
            with provider.access():
                admitted.append((version, (tmp_path / ".workspace-version").read_text().strip()))
                time.sleep(0.2)
        except upgrade.WorkspaceVersionError:
            refused.append(version)

    threads = [threading.Thread(target=run, args=(version,)) for version in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(admitted) == 1, (admitted, refused)
    assert len(refused) == 1, (admitted, refused)
    version, stamp = admitted[0]
    assert stamp == str(version)


@pytest.mark.parametrize("existing", [False, True])
def test_installed_upgrade_check_changes_nothing(tmp_path, existing):
    root = tmp_path / "workspace"
    if existing:
        (root / "vault/config").mkdir(parents=True)
    before = sorted(tmp_path.rglob("*"))
    result = subprocess.run(
        [sys.executable, "-m", "csp.cli", "--workspace", str(root), "workspace", "upgrade", "--check"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "CSP_WORKSPACE": str(root), "CSP_TELEMETRY": "0"},
    )
    assert result.returncode == 0, result.stderr
    assert "is current" in result.stdout
    assert sorted(tmp_path.rglob("*")) == before


def _refusal(root: Path, *arguments: str) -> dict:
    result = CliRunner().invoke(app, ["--workspace", str(root), "--output", "json", *arguments])
    assert result.exit_code == 1, result.output
    return json.loads(result.output)["error"]


def _commands(error: dict) -> dict[str, list[str]]:
    return {step["action"]: step["command"] for step in error["next_steps"] if "command" in step}


def test_older_workspace_refusal_targets_the_resolved_workspace(tmp_path, monkeypatch):
    root = tmp_path / "other workspace"
    _version(root)
    monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
    monkeypatch.setattr(
        upgrade, "WORKSPACE_MIGRATIONS", {1: WorkspaceMigration(("vault/config/config.yml",), dict, "Test")}
    )
    error = _refusal(root, "config", "get")
    resolved = str(root.resolve())
    assert error["condition"] == "older_format"
    assert (error["workspace"], error["recorded_version"], error["supported_version"]) == (resolved, 1, 2)
    assert (error["work_started"], error["retryable"]) == (False, False)
    assert [step["action"] for step in error["next_steps"]] == ["preview", "upgrade", "retry"]
    assert _commands(error) == {
        "preview": ["csp", "--workspace", resolved, "workspace", "upgrade", "--check"],
        "upgrade": ["csp", "--workspace", resolved, "workspace", "upgrade"],
    }
    text = CliRunner().invoke(app, ["--workspace", str(root), "config", "get"]).output
    assert f"csp --workspace '{resolved}' workspace upgrade --check" in text


def test_newer_workspace_refusal_points_to_a_newer_cli(tmp_path):
    _version(tmp_path, "7")
    error = _refusal(tmp_path, "config", "get")
    assert error["condition"] == "newer_format"
    assert (error["recorded_version"], error["supported_version"]) == (7, 1)
    assert [step["action"] for step in error["next_steps"]] == ["use_newer_cli"]
    assert _commands(error) == {}
    assert "Do not edit the version" in error["next_steps"][0]["description"]


def test_malformed_version_refusal_asks_for_diagnosis_not_edits(tmp_path):
    _version(tmp_path, "banana")
    error = _refusal(tmp_path, "config", "get")
    assert error["condition"] == "malformed_version"
    assert error["recorded_version"] is None
    assert [step["action"] for step in error["next_steps"]] == ["diagnose"]
    assert "Do not edit the version" in error["next_steps"][0]["description"]


def test_interrupted_upgrade_refusal_explains_recovery_and_retry(tmp_path, monkeypatch):
    _format_2(monkeypatch)
    _interrupted(tmp_path, stamp="1")
    error = _refusal(tmp_path, "config", "get")
    assert error["condition"] == "interrupted_upgrade"
    assert [step["action"] for step in error["next_steps"]] == ["preview", "recover", "retry"]
    assert _commands(error)["recover"][-2:] == ["workspace", "upgrade"]


def test_busy_upgrade_is_retryable_and_did_not_start(tmp_path):
    original = _old_workspace(tmp_path)
    with upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path).inspect():
        with pytest.raises(upgrade.WorkspaceVersionError) as refused:
            _provider(tmp_path).upgrade()
    error = refused.value.document()
    assert error["condition"] == "workspace_busy"
    assert (error["retryable"], error["work_started"]) == (True, False)
    assert [step["action"] for step in error["next_steps"]] == ["retry", "identify_client"]
    assert "stop" not in str(error).lower()
    assert (tmp_path / "vault/config/stores.yml").read_bytes() == original


def test_upgrade_preview_explains_the_change_in_text(tmp_path, monkeypatch):
    root = tmp_path / "other workspace"
    _version(root)
    monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
    monkeypatch.setattr(
        upgrade,
        "WORKSPACE_MIGRATIONS",
        {1: WorkspaceMigration(("vault/config/stores.yml",), dict, "Move store aliases into the registry")},
    )
    result = CliRunner().invoke(app, ["--workspace", str(root), "workspace", "upgrade", "--check"])
    assert result.exit_code == 0, result.output
    resolved = str(root.resolve())
    assert "Format 1 to 2: Move store aliases into the registry" in result.output
    assert "Files: vault/config/stores.yml" in result.output
    assert "CSP CLIs that support only format 1 refuse it" in result.output
    assert f"{resolved}/.backups/workspace. There is no restore command." in result.output
    assert f"csp --workspace '{resolved}' workspace upgrade" in result.output
    assert not (root / ".backups").exists()


CONFIG = "vault/config/config.yml"


def _interrupted(root: Path, *, stamp: str, source: int = 1, target: int = 2, before: bytes = b"format: 1\n") -> None:
    """Record a valid interrupted conversion of CONFIG from *source* to *target*, as a crash leaves it."""
    identifier = "c" * 32
    backup = root / ".backups/workspace" / identifier
    backup.mkdir(parents=True)
    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "source_version": source,
                "target_version": target,
                "files": [{"path": CONFIG, "present": True, "mode": 0o600}],
            }
        )
    )
    (backup / "0.before").write_bytes(before)
    (root / CONFIG).parent.mkdir(parents=True, exist_ok=True)
    if not (root / CONFIG).exists():
        (root / CONFIG).write_bytes(b"format: 2\n")
    (root / ".workspace-upgrade").write_text(identifier)
    _version(root, stamp)


def _format_2(monkeypatch, convert=dict) -> None:
    monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
    monkeypatch.setattr(
        upgrade, "WORKSPACE_MIGRATIONS", {1: WorkspaceMigration((CONFIG,), convert, "Rename the format key")}
    )


def _follow(root: Path, step: dict, *, output: str = "json"):
    command = step["command"]
    assert command[:3] == ["csp", "--workspace", str(root.resolve())]
    return CliRunner().invoke(app, ["--output", output, *command[1:]])


def _tree(root: Path) -> dict[str, bytes | None]:
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None for p in sorted(root.rglob("*"))}


def test_preview_after_a_stamped_crash_plans_from_the_restored_format(tmp_path, monkeypatch):
    def convert(files):
        assert files[CONFIG] == b"format: 1\n"
        return {CONFIG: b"plugin: {}\n"}

    _format_2(monkeypatch, convert)
    _interrupted(tmp_path, stamp="2")
    refusal = _refusal(tmp_path, "config", "get")
    assert refusal["condition"] == "interrupted_upgrade"
    steps = {step["action"]: step for step in refusal["next_steps"]}
    before = _tree(tmp_path)

    preview = _follow(tmp_path, steps["preview"])
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.output)
    resolved = str(tmp_path.resolve())
    assert plan["workspace_version"] == 1
    assert plan["recovery"] == {
        "backup": f"{resolved}/.backups/workspace/{'c' * 32}",
        "restores_version": 1,
        "files": [CONFIG],
    }
    assert [(step["source"], step["target"], step["description"]) for step in plan["steps"]] == [
        (1, 2, "Rename the format key")
    ]
    assert plan["apply_command"] == ["csp", "--workspace", resolved, "workspace", "upgrade"]
    text = _follow(tmp_path, steps["preview"], output="plain").output
    assert "undone first: 1 files" in text
    assert "Format 1 to 2: Rename the format key" in text
    assert "To apply, run:" in text
    assert _tree(tmp_path) == before

    assert _follow(tmp_path, steps["recover"]).exit_code == 0
    assert (tmp_path / CONFIG).read_bytes() == b"plugin: {}\n"
    assert (tmp_path / ".workspace-version").read_text() == "2\n"
    assert not (tmp_path / ".workspace-upgrade").exists()
    assert CliRunner().invoke(app, ["--workspace", str(tmp_path), "config", "get"]).exit_code == 0


def test_a_refused_recovery_leaves_the_workspace_as_it_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(upgrade, "CURRENT_WORKSPACE_VERSION", 2)
    monkeypatch.setattr(upgrade, "WORKSPACE_MIGRATIONS", {})
    _interrupted(tmp_path, stamp="2")
    before = _tree(tmp_path)
    with pytest.raises(upgrade.WorkspaceVersionError) as refused:
        upgrade.WorkspaceUpgradeFileSystemProvider(tmp_path).upgrade()
    error = refused.value.document()
    assert (error["condition"], error["work_started"]) == ("unsupported_upgrade", False)
    assert "nothing in the workspace changed" in str(refused.value)
    assert _tree(tmp_path) == before


def test_an_older_cli_is_sent_to_a_newer_cli_instead_of_into_recovery(tmp_path):
    _interrupted(tmp_path, stamp="1")
    before = _tree(tmp_path)
    error = _refusal(tmp_path, "config", "get")
    assert error["condition"] == "newer_format"
    assert (error["recorded_version"], error["supported_version"]) == (2, 1)
    (step,) = error["next_steps"]
    assert step["action"] == "use_newer_cli"
    assert "format 2" in step["description"]
    for arguments in (["workspace", "upgrade", "--check"], ["workspace", "upgrade"]):
        followed = _refusal(tmp_path, *arguments)
        assert (followed["condition"], followed["recorded_version"]) == ("newer_format", 2)
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("damage", ["skips_a_format", "missing_backup", "bad_identifier"])
def test_a_damaged_recovery_record_is_diagnosed_not_treated_as_newer(tmp_path, monkeypatch, damage):
    _format_2(monkeypatch)
    _interrupted(tmp_path, stamp="1", target=3 if damage == "skips_a_format" else 2)
    if damage == "missing_backup":
        (tmp_path / ".backups/workspace" / ("c" * 32) / "0.before").unlink()
    if damage == "bad_identifier":
        (tmp_path / ".workspace-upgrade").write_text("not-an-identifier")
    before = _tree(tmp_path)
    for arguments in (["config", "get"], ["workspace", "upgrade", "--check"], ["workspace", "upgrade"]):
        error = _refusal(tmp_path, *arguments)
        assert error["condition"] == "invalid_recovery"
        assert [step["action"] for step in error["next_steps"]] == ["diagnose"]
        assert "Do not delete the record" in error["next_steps"][0]["description"]
    assert _tree(tmp_path) == before
