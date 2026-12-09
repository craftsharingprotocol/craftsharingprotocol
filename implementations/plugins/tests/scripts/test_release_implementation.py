"""Release preflight validation."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest


@pytest.fixture
def release_script(tmp_path: Path, plugin_root: Path, fake_cmd):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / "release_implementation.sh"
    shutil.copyfile(plugin_root.parents[2] / "scripts/release_implementation.sh", path)
    fake_cmd(
        "git",
        {
            f"-C {tmp_path} rev-parse --abbrev-ref HEAD": {"stdout": "main\n"},
            "default": {"exit": 99, "stderr": "Unexpected release operation\n"},
        },
    )
    return path


def test_release_preflight_accepts_code_only_release(release_script: Path, run_script, fake_cmd, bin_dir: Path):
    root = release_script.parent.parent
    changelog = root / "implementations" / "docs" / "CHANGELOG.md"
    changelog.parent.mkdir(parents=True)
    changelog.write_text("## [0.10.0] 2026-11-17\n")
    fake_cmd(
        "git",
        {
            f"-C {root} rev-parse --abbrev-ref HEAD": {"stdout": "main\n"},
            f"-C {root} status --porcelain": {"stdout": " M implementations/docs/CHANGELOG.md\n"},
            "default": {"exit": 99, "stderr": "Unexpected release operation\n"},
        },
    )
    (bin_dir / "uv").unlink()
    fake_cmd("uv", {"default": {"exit": 97, "stderr": "Release execution reached\n"}})

    result = run_script(str(release_script), "0.9.0", "0.10.0")

    assert result.returncode == 97
    assert "Pre-flight checks passed." in result.stdout
    assert "Release execution reached" in result.stderr
    assert "Migration script not found" not in result.stderr


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("00.9.0", "0.10.0", "not valid semver"),
        ("0.9.0", "0.010.0", "not valid semver"),
        ("0.9", "0.10.0", "not valid semver"),
        ("0.9.0", "0.9.0", "must be greater"),
        ("0.10.0", "0.9.0", "must be greater"),
    ],
)
def test_release_preflight_rejects_invalid_versions_and_non_forward_changes(
    release_script, run_script, old, new, message
):
    result = run_script(str(release_script), old, new)

    assert result.returncode == 1
    assert message in result.stderr
    assert "Unexpected release operation" not in result.stderr


def test_release_uses_the_shared_plugin_tag(release_script: Path, run_script, fake_cmd, bin_dir: Path):
    root = release_script.parent.parent
    changelog = root / "implementations/docs/CHANGELOG.md"
    changelog.parent.mkdir(parents=True)
    changelog.write_text("## [0.10.0] 2026-11-17\n")
    marketplace = root / ".claude-plugin/marketplace.json"
    marketplace.parent.mkdir()
    marketplace.write_text(
        '{"plugins": [{"name":"csp","source":{"ref":"v0.9.0"}},{"name":"csp-future","source":{"ref":"v0.9.0"}}]}\n'
    )
    (root / "implementations/plugins/csp").mkdir(parents=True)
    notes = release_script.parent / "changelog_extract.sh"
    notes.write_text("#!/bin/sh\nprintf '%s\\n' 'Release notes'\n")
    notes.chmod(0o755)
    tag = "csp--v0.10.0"
    push = f"-C {root} push --atomic origin main refs/tags/{tag}"
    release = f"release create {tag} --verify-tag --latest --title CSP plugin and CLI v0.10.0 --notes Release notes"
    fake_cmd(
        "git",
        {
            f"-C {root} rev-parse --abbrev-ref HEAD": {"stdout": "main\n"},
            f"-C {root} status --porcelain": {},
            f"-C {root} log --format=%s -1": {"stdout": "chore: release v0.10.0\n"},
            f"-C {root} add .claude-plugin/marketplace.json": {},
            f"-C {root} commit --amend --no-edit": {},
            f"-C {root} show-ref --verify --quiet refs/tags/{tag}": {"exit": 1},
            push: {"stdout": "Pushed shared tag\n"},
        },
    )
    fake_cmd("make", {f"-C {root} check-full": {}})
    fake_cmd("claude", {"plugin tag": {"stdout": "Validated plugin tag\n"}})
    fake_cmd("gh", {f"release view {tag}": {"exit": 1}, release: {"stdout": "Published shared release\n"}})
    real_uv = (bin_dir / "uv").resolve()
    (bin_dir / "uv").unlink()
    uv_stub = bin_dir / "uv"
    uv_stub.write_text(
        f'#!/bin/sh\nif [ "$2" = --project ]; then printf "0.10.0\\n"; exit; fi\nexec "{real_uv}" "$@"\n'
    )
    uv_stub.chmod(0o755)

    result = run_script(str(release_script), "0.9.0", "0.10.0")

    assert result.returncode == 0, result.stderr
    assert "Validated plugin tag" in result.stdout
    assert "Pushed shared tag" in result.stdout
    assert "Published shared release" in result.stdout
    assert f'"ref": "{tag}"' in marketplace.read_text()
    assert '"ref": "v0.9.0"' in marketplace.read_text()
