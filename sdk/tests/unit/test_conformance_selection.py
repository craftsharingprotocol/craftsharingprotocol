"""Specification checks require an explicit checkout and matching commit."""

import runpy
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("missing", ["CSP_SPEC_ROOT", "CSP_SPEC_REVISION"])
def test_missing_specification_selection(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    """Unselected integration checks fail before collecting cases."""
    monkeypatch.setenv("CSP_SPEC_ROOT", "/selected/specification")
    monkeypatch.setenv("CSP_SPEC_REVISION", "a" * 40)
    monkeypatch.delenv(missing)
    configure = runpy.run_path(str(Path(__file__).parents[1] / "integration/conftest.py"))["pytest_configure"]
    with pytest.raises(pytest.UsageError, match="Set CSP_SPEC_ROOT and CSP_SPEC_REVISION"):
        configure()


@pytest.mark.parametrize("git", [None, "/usr/bin/git"])
@pytest.mark.parametrize(("returncode", "revision"), [(0, "a" * 40), (0, "b" * 40), (128, "")])
def test_specification_revision_gate(
    monkeypatch: pytest.MonkeyPatch, git: str | None, returncode: int, revision: str
) -> None:
    """Missing git, invalid checkouts, and mismatched commits cannot report success."""
    monkeypatch.setenv("CSP_SPEC_ROOT", "/selected/specification")
    monkeypatch.setenv("CSP_SPEC_REVISION", "a" * 40)
    monkeypatch.setattr(shutil, "which", Mock(return_value=git))
    run = Mock(return_value=subprocess.CompletedProcess([], returncode, stdout=revision + "\n"))
    monkeypatch.setattr(subprocess, "run", run)
    configure = runpy.run_path(str(Path(__file__).parents[1] / "integration/conftest.py"))["pytest_configure"]
    if git and not returncode and revision == "a" * 40:
        configure()
        assert run.call_args.args[0] == [git, "-C", "/selected/specification", "rev-parse", "HEAD"]
    else:
        with pytest.raises(pytest.UsageError):
            configure()
    if git is None:
        run.assert_not_called()
