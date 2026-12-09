"""Tests for implementations/plugins/csp/hooks/sync_cli_version.sh.

`claude plugin update` only refreshes the plugin's markdown/hooks cache; it
has no idea a separately-installed `csp` binary exists. This hook compares the
installed CLI's provenance with the plugin's own source and repairs drift by
re-running the plugin's own install_csp_cli.sh.
These stub that script so no real `uv tool install` or network call happens
in a test. The script never emits stdout of its own (this is infra, not
something Claude needs to see), so assertions read session_start_err.log --
the same shared failure log session_start.sh writes to -- instead of stdout.
"""

from __future__ import annotations

import json
import shlex
import shutil
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_claude_config(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "unregistered-claude-config"))


@pytest.fixture
def packaged_csp(real_csp, bin_dir, tmp_path):
    metadata = tmp_path / "csp.dist-info"
    metadata.mkdir()
    code = (
        "from importlib.metadata import PathDistribution; from pathlib import Path; "
        "from csp.providers import installation; "
        f"installation.distribution = lambda name: PathDistribution(Path({str(metadata)!r})); "
        "from csp.cli import run; run()"
    )
    real_csp.unlink()
    real_csp.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -c {shlex.quote(code)} "$@"\n')
    real_csp.chmod(0o755)
    return metadata


def _plugin_root(tmp_path: Path, *, plugin_version: str) -> Path:
    plugin_root = tmp_path / "csp" / plugin_version
    (plugin_root / ".claude-plugin").mkdir(parents=True)
    (plugin_root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps(
            {"version": plugin_version, "repository": "https://github.com/craftsharingprotocol/craftsharingprotocol"}
        )
    )
    (plugin_root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        Path(__file__).resolve().parents[2] / "csp/scripts/cli_source.sh", plugin_root / "scripts/cli_source.sh"
    )
    return plugin_root


def _add_installer_stub(plugin_root: Path, *, exit_code: int = 0) -> Path:
    installer = plugin_root / "scripts" / "install_csp_cli.sh"
    installer.write_text(f'#!/bin/bash\necho INSTALLER_RAN "$@"\nexit {exit_code}\n')
    installer.chmod(0o755)
    return installer


def _err_log(csp_workspace: Path) -> str:
    log_path = csp_workspace / "logs" / "session_start_err.log"
    return log_path.read_text() if log_path.exists() else ""


@pytest.mark.parametrize("installed_commit", ["a" * 40, "b" * 40, None])
@pytest.mark.parametrize("plugin_version", ["0.1.0", "9.9.9"])
def test_canary_syncs_exact_commit_at_the_same_version(
    packaged_csp, run_script, csp_env, csp_workspace, tmp_path, installed_commit, plugin_version
):
    root = _plugin_root(tmp_path, plugin_version=plugin_version)
    canary = tmp_path / "csp-canary" / plugin_version
    canary.parent.mkdir()
    root.rename(canary)
    _add_installer_stub(canary)
    revision = "a" * 40
    config = tmp_path / "claude-config"
    (config / "plugins").mkdir(parents=True)
    (config / "plugins/installed_plugins.json").write_text(
        json.dumps(
            {"plugins": {"csp-canary@craft-sharing-protocol": [{"installPath": str(canary), "gitCommitSha": revision}]}}
        )
    )
    if installed_commit:
        (packaged_csp / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": "https://github.com/craftsharingprotocol/craftsharingprotocol.git",
                    "vcs_info": {"vcs": "git", "commit_id": installed_commit},
                }
            )
        )
    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(canary), "CLAUDE_CONFIG_DIR": str(config)},
    )
    assert result.returncode == 0, result.stderr
    assert ("INSTALLER_RAN --force" in _err_log(csp_workspace)) == (installed_commit != revision)


@pytest.mark.parametrize("channel", ["csp", "csp-canary"])
def test_marketplace_sync_preserves_editable_override(real_csp, run_script, csp_env, csp_workspace, tmp_path, channel):
    root = _plugin_root(tmp_path, plugin_version="9.9.9")
    if channel == "csp-canary":
        canary = tmp_path / channel / "9.9.9"
        canary.parent.mkdir()
        root.rename(canary)
        root = canary
    _add_installer_stub(root)
    result = run_script("hooks/sync_cli_version.sh", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(root)})
    assert result.returncode == 0, result.stderr
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


def test_canary_without_source_identity_reports_failure(packaged_csp, run_script, csp_env, csp_workspace, tmp_path):
    root = _plugin_root(tmp_path, plugin_version="9.9.9")
    canary = tmp_path / "csp-canary" / "9.9.9"
    canary.parent.mkdir()
    root.rename(canary)
    _add_installer_stub(canary)
    result = run_script("hooks/sync_cli_version.sh", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(canary)})
    assert result.returncode == 1
    assert "cannot determine" in result.stderr
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


@pytest.mark.parametrize("selection", ["same", "different", "packaged"])
def test_local_environments_require_explicit_installation(
    packaged_csp, run_script, csp_env, csp_workspace, tmp_path, selection
):
    root = tmp_path / "checkout/implementations/plugins/csp"
    source = root.parent.parent / "clients/cli"
    source.mkdir(parents=True)
    (source / "pyproject.toml").write_text('[project]\nname = "csp"\nversion = "0.1.0"\n')
    (source / "dirty.py").write_text('value = "uncommitted"\n')
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/plugin.json").write_text(json.dumps({"version": "9.9.9"}))
    (root / "scripts").mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[2] / "csp/scripts/cli_source.sh", root / "scripts/cli_source.sh")
    _add_installer_stub(root)
    if selection != "packaged":
        installed_source = source if selection == "same" else tmp_path / "another-checkout/csp-cli"
        (packaged_csp / "direct_url.json").write_text(
            json.dumps({"url": installed_source.as_uri(), "dir_info": {"editable": True}})
        )
    result = run_script("hooks/sync_cli_version.sh", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(root)})
    assert result.returncode == 0, result.stderr
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)
    assert (source / "dirty.py").read_text() == 'value = "uncommitted"\n'


def test_healthy_cli_without_metadata_requires_explicit_selection(fake_cmd, run_script, csp_env, tmp_path):
    fake_cmd("csp", {"--output plain --version": {"stdout": "0.1.0\n"}, "default": {"exit": 2}})
    root = _plugin_root(tmp_path, plugin_version="0.1.0")
    _add_installer_stub(root)
    result = run_script("hooks/sync_cli_version.sh", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(root)})
    assert result.returncode == 1
    assert "installation details are unavailable" in result.stderr


def test_failed_version_check_is_not_a_successful_sync(
    real_csp, fake_cmd, run_script, csp_env, csp_workspace, tmp_path
):
    root = _plugin_root(tmp_path, plugin_version="0.1.0")
    _add_installer_stub(root)
    fake_cmd("jq", {"default": {"exit": 127}})
    result = run_script("hooks/sync_cli_version.sh", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(root)})
    assert result.returncode == 1
    assert "Ensure jq is installed" in result.stderr
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


def test_reinstalls_when_installed_cli_is_behind_the_plugin(packaged_csp, run_script, csp_env, csp_workspace, tmp_path):
    plugin_root = _plugin_root(tmp_path, plugin_version="9.9.9")
    _add_installer_stub(plugin_root)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0
    assert "INSTALLER_RAN --force" in _err_log(csp_workspace)


@pytest.mark.parametrize("installed_commit", [None, "b" * 40])
def test_release_sync_compares_only_versions(
    packaged_csp, run_script, csp_env, csp_workspace, tmp_path, real_csp_version, installed_commit
):
    if installed_commit:
        (packaged_csp / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": "https://ghe.example.com/dev/csp.git",
                    "vcs_info": {"vcs": "git", "commit_id": installed_commit},
                }
            )
        )
    installed = real_csp_version
    plugin_root = _plugin_root(tmp_path, plugin_version=installed)
    _add_installer_stub(plugin_root)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


def test_logs_failure_without_crashing(packaged_csp, run_script, csp_env, csp_workspace, tmp_path, real_csp_version):
    installed = real_csp_version
    plugin_root = _plugin_root(tmp_path, plugin_version="9.9.9")
    _add_installer_stub(plugin_root, exit_code=1)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0
    log = _err_log(csp_workspace)
    assert "INSTALLER_RAN --force" in log
    assert f"install_csp_cli.sh --force ({installed} -> 9.9.9) failed" in log


def test_missing_installer_does_not_crash(packaged_csp, run_script, csp_env, csp_workspace, tmp_path):
    plugin_root = _plugin_root(tmp_path, plugin_version="9.9.9")
    # scripts/install_csp_cli.sh deliberately not created.

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0


def test_missing_plugin_json_does_not_crash(packaged_csp, run_script, csp_env, csp_workspace, tmp_path):
    plugin_root = tmp_path / "csp" / "9.9.9"
    (plugin_root / "scripts").mkdir(parents=True)
    # No .claude-plugin/plugin.json at all.
    _add_installer_stub(plugin_root)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


def test_skips_entirely_without_claude_plugin_root(packaged_csp, run_script, csp_env, csp_workspace):
    result = run_script("hooks/sync_cli_version.sh", env=csp_env)

    assert result.returncode == 0
    assert _err_log(csp_workspace) == ""


def test_skips_entirely_without_csp_on_path(run_script, csp_env, csp_workspace, tmp_path):
    # Deliberately no `real_csp` fixture: PATH has no csp at all.
    plugin_root = _plugin_root(tmp_path, plugin_version="9.9.9")
    _add_installer_stub(plugin_root)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


def _broken_csp(bin_dir: Path) -> None:
    csp = bin_dir / "csp"
    csp.write_text("#!/bin/bash\necho \"ModuleNotFoundError: No module named 'x'\" >&2\nexit 1\n")
    csp.chmod(0o755)


def test_crashing_cli_requires_explicit_repair(run_script, bin_dir, csp_env, csp_workspace, tmp_path):
    _broken_csp(bin_dir)
    plugin_root = _plugin_root(tmp_path, plugin_version="1.2.3")
    _add_installer_stub(plugin_root)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 1
    assert "installation details are unavailable" in result.stderr
    assert f'bash "{plugin_root}/scripts/install_csp_cli.sh" --force' in result.stderr
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)


def test_waits_instead_of_reinstalling_while_another_repair_holds_the_lock(
    packaged_csp, run_script, bin_dir, csp_env, csp_workspace, tmp_path
):
    plugin_root = _plugin_root(tmp_path, plugin_version="9.9.9")
    _add_installer_stub(plugin_root)
    lock = csp_workspace / ".cache" / "cli-sync.lock"
    lock.mkdir(parents=True)
    # Release the other repair's lock only after the hook starts waiting.
    sleeper = bin_dir / "sleep"
    sleeper.write_text(f"#!/bin/sh\nrmdir {shlex.quote(str(lock))}\n")
    sleeper.chmod(0o755)

    result = run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0
    assert "INSTALLER_RAN" not in _err_log(csp_workspace)
    assert not lock.exists()


def test_releases_the_lock_after_syncing(packaged_csp, run_script, csp_env, csp_workspace, tmp_path):
    plugin_root = _plugin_root(tmp_path, plugin_version="9.9.9")
    _add_installer_stub(plugin_root)

    run_script(
        "hooks/sync_cli_version.sh",
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert not (csp_workspace / ".cache" / "cli-sync.lock").exists()
