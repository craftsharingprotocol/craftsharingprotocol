"""Teardown moves the workspace to a dated backup and never touches a store."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _no_remote_calls(fake_cmd, csp_workspace: Path) -> None:
    fake_cmd("gh", {"default": {"exit": 1, "stderr": "gh must not be called\n"}})
    fake_cmd(
        "csp",
        {
            "--output json config get": {"stdout": json.dumps({"csp": {"workspace": str(csp_workspace)}})},
            "default": {"exit": 1, "stderr": "teardown must only read the workspace path\n"},
        },
    )


def _backup(home: Path) -> Path:
    return home / f".csp.bak.{time.strftime('%Y%m%d')}"


def test_moves_the_workspace_to_a_dated_backup(run_script, csp_workspace: Path, isolated_home: Path) -> None:
    (csp_workspace / "marker").write_text("kept")

    result = run_script("scripts/uninstall_teardown.sh")

    assert result.returncode == 0, result.stderr
    assert "Backed up:" in result.stdout
    assert not csp_workspace.exists()
    assert (_backup(isolated_home) / "marker").read_text() == "kept"


def test_replaces_a_backup_from_the_same_day(run_script, csp_workspace: Path, isolated_home: Path) -> None:
    stale = _backup(isolated_home)
    stale.mkdir()
    (stale / "old").write_text("old")
    (csp_workspace / "new").write_text("new")

    result = run_script("scripts/uninstall_teardown.sh")

    assert result.returncode == 0, result.stderr
    assert (stale / "new").exists()
    assert not (stale / "old").exists()


def test_a_missing_workspace_is_not_an_error(run_script, csp_workspace: Path, isolated_home: Path) -> None:
    csp_workspace.rmdir()

    result = run_script("scripts/uninstall_teardown.sh")

    assert result.returncode == 0, result.stderr
    assert "Backed up:" not in result.stdout
