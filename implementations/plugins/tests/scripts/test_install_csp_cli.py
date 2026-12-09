"""Canonical CLI source selection without network or tool-environment writes."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "csp"


@pytest.mark.parametrize(
    "mode",
    [
        "local",
        "registered-local",
        "release",
        "full-release",
        "canary",
        "full-canary",
        "unknown-canary",
        "invalid-canary",
        "nested-canary",
        "symlinked-canary",
    ],
)
@pytest.mark.parametrize("host", ["github.com/craftsharingprotocol/craftsharingprotocol", "ghe.example.com/dev/csp"])
def test_installer_selects_source(tmp_path, bin_dir, fake_cmd, run_script, csp_env, mode, host):
    root = tmp_path / (
        "checkout/implementations/plugins/csp"
        if mode in {"local", "registered-local"}
        else f"cache/{'csp' if mode == 'release' else 'csp-canary'}/1.2.3"
    )
    if mode in {"full-canary", "full-release"}:
        root = root / "implementations/plugins/csp"
    (root / "scripts").mkdir(parents=True)
    (root / ".claude-plugin").mkdir()
    for name in ("cli_source.sh", "install_csp_cli.sh"):
        shutil.copyfile(PLUGIN / "scripts" / name, root / "scripts" / name)
    (root / ".claude-plugin/plugin.json").write_text(json.dumps({"version": "1.2.3", "repository": f"https://{host}"}))
    if mode == "nested-canary":
        subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.test",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--quiet",
                "--allow-empty",
                "-m",
                "unrelated app",
            ],
            check=True,
            capture_output=True,
        )
    source = root.parent.parent / "clients/cli"
    if mode in {"local", "registered-local", "full-canary", "full-release"}:
        source.mkdir(parents=True)
        (source / "pyproject.toml").write_text('[project]\nname = "csp"\nversion = "1.2.3"\n')
        (source / "dirty.py").write_text("uncommitted\n")
    registry = tmp_path / "config/plugins"
    registry.mkdir(parents=True)
    revision = "a" * 40
    entry = root
    if mode == "symlinked-canary":
        link = tmp_path / "linked"
        link.symlink_to(tmp_path / "cache")
        entry = link / "csp-canary/1.2.3"
    if mode in {"canary", "full-canary", "registered-local", "full-release", "invalid-canary", "symlinked-canary"}:
        key = "csp-dev@local" if mode == "registered-local" else "csp-canary@craft-sharing-protocol"
        if mode == "full-release":
            key = "csp@craft-sharing-protocol"
        (registry / "installed_plugins.json").write_text(
            json.dumps(
                {
                    "plugins": {
                        key: [
                            {
                                "installPath": str(
                                    root.parents[2] if mode in {"full-canary", "full-release"} else entry
                                ),
                                "gitCommitSha": "short" if mode == "invalid-canary" else revision,
                            }
                        ]
                    }
                }
            )
        )
    marker = tmp_path / "install-args"
    (bin_dir / "uv").unlink(missing_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{marker}"\n')
    uv.chmod(0o755)
    fake_cmd("gh", {"auth status": {"exit": 0}, "config get": {"stdout": "https\n"}})
    git_marker = tmp_path / "git-called"
    git = bin_dir / "git"
    git.write_text(f'#!/bin/sh\ntouch "{git_marker}"\nexit 1\n')
    git.chmod(0o755)
    result = run_script(
        str(entry / "scripts/install_csp_cli.sh"),
        "--force",
        env={**csp_env, "CLAUDE_CONFIG_DIR": str(registry.parent)},
        timeout=10,
    )
    assert not git_marker.exists()
    if mode in {"unknown-canary", "invalid-canary", "nested-canary"}:
        assert result.returncode == 1
        assert "cannot determine" in result.stderr
        assert not marker.exists()
    else:
        assert result.returncode == 0, result.stderr
        args = marker.read_text().splitlines()
        assert args[:3] == ["tool", "install", "--force"]
        if mode in {"local", "registered-local"}:
            assert args[3:] == ["--editable", str(source)]
            assert (source / "dirty.py").read_text() == "uncommitted\n"
        else:
            expected = revision if mode in {"canary", "full-canary", "symlinked-canary"} else "csp--v1.2.3"
            assert args[3:] == [f"csp @ git+https://{host}.git@{expected}#subdirectory=implementations/clients/cli"]
