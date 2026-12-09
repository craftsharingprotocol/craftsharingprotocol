"""Package version bumps while the specification is a draft."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="bump_implementation_version.sh uses BSD sed")


@pytest.fixture
def checkout(tmp_path: Path, plugin_root: Path, bin_dir: Path) -> Path:
    repo_scripts = plugin_root.parents[2] / "scripts"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(repo_scripts / "bump_implementation_version.sh", scripts / "bump_implementation_version.sh")
    (scripts / "build_plugin_package.py").write_text("#!/bin/bash\nexit 0\n")
    (scripts / "build_plugin_package.py").chmod(0o755)
    manifest = tmp_path / "implementations/plugins/csp/.claude-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": "0.1.0"}))
    pyproject = tmp_path / "implementations/clients/cli/pyproject.toml"
    pyproject.parent.mkdir(parents=True)
    pyproject.write_text('[project]\nname = "csp"\nversion = "0.1.0"\n')
    model = tmp_path / "specification/spec/data-model.md"
    model.parent.mkdir(parents=True)
    model.write_text("status=draft\n")
    real_uv = (bin_dir / "uv").resolve()
    (bin_dir / "uv").unlink()
    (bin_dir / "uv").write_text(
        f'#!/bin/bash\nif [[ "$1" == lock ]]; then echo "$*" >> "{tmp_path / "uv-lock.log"}"; exit 0; fi\n'
        f'exec "{real_uv}" "$@"\n'
    )
    (bin_dir / "uv").chmod(0o755)
    return tmp_path


def test_draft_specification_allows_a_package_version_bump(checkout: Path, run_script):
    result = run_script(str(checkout / "scripts/bump_implementation_version.sh"), "0.1.1")

    assert result.returncode == 0, result.stderr
    assert 'version = "0.1.1"' in (checkout / "implementations/clients/cli/pyproject.toml").read_text()
    plugin = checkout / "implementations/plugins/csp/.claude-plugin/plugin.json"
    assert json.loads(plugin.read_text())["version"] == "0.1.1"
    assert (checkout / "specification/spec/data-model.md").read_text() == "status=draft\n"


def test_bump_refreshes_the_lockfiles_that_record_the_cli_version(checkout: Path, run_script):
    result = run_script(str(checkout / "scripts/bump_implementation_version.sh"), "0.15.1")

    assert result.returncode == 0, result.stderr
    assert (checkout / "uv-lock.log").read_text().splitlines() == [
        f"lock --project {checkout / project}"
        for project in (
            "implementations/clients/cli",
            "implementations/plugins/tests",
        )
    ]


def test_bump_rejects_a_non_semver_version(checkout: Path, run_script):
    result = run_script(str(checkout / "scripts/bump_implementation_version.sh"), "next")

    assert result.returncode == 1
    assert "not valid semver" in result.stderr
