"""Init points the built-in auditor at this installation's interpreter when the one it names is gone."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from csp.workflow.init import run_workspace_init
from csp.workflow.security_auditor import default_registry
from csp.workspace import Workspace

GONE = "/nonexistent/source-install/bin/python"
MODULE = "csp.workflow.security_auditor"


@pytest.fixture
def ws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Workspace:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    workspace = Workspace(root=tmp_path / ".csp")
    assert run_workspace_init(workspace).success
    return workspace


def _registry_text(command: list[str], comment: str = "") -> str:
    entry = yaml.safe_dump({"auditors": {"security": {"command": command, "version": "1"}}}, sort_keys=False)
    return f"{comment}schema_version: 1\n{entry}"


def _command(ws: Workspace, name: str = "security") -> list[str]:
    return ws.auditors_fs_provider().load().auditors[name].command


def test_a_fresh_workspace_runs_the_built_in_auditor_with_this_interpreter(ws: Workspace) -> None:
    assert _command(ws) == [sys.executable, "-m", MODULE]


def test_an_interpreter_that_no_longer_exists_is_replaced(ws: Workspace) -> None:
    path = ws.auditors_fs_provider().path
    path.write_text(path.read_text().replace(sys.executable, GONE))
    assert GONE in path.read_text()

    assert run_workspace_init(ws).success

    assert _command(ws) == [sys.executable, "-m", MODULE]


@pytest.mark.parametrize(
    "gone", ["/unavailable/José/python", "/unavailable/it's here/py thon", "/unavailable/#hash/python"]
)
def test_an_interpreter_path_that_yaml_must_escape_is_replaced(ws: Workspace, gone: str) -> None:
    path = ws.auditors_fs_provider().path
    path.write_text(_registry_text([gone, "-m", MODULE], "# keep me\n"))

    assert run_workspace_init(ws).success

    assert _command(ws) == [sys.executable, "-m", MODULE]
    assert path.read_text().startswith("# keep me\n")


def test_an_old_path_repeated_in_a_comment_does_not_stop_the_replacement(ws: Workspace) -> None:
    path = ws.auditors_fs_provider().path
    path.write_text(_registry_text([GONE, "-m", MODULE], f"# was run by {GONE}\n"))

    assert run_workspace_init(ws).success

    assert path.read_text().startswith(f"# was run by {GONE}\n")
    assert _command(ws)[0] == sys.executable


def test_a_working_interpreter_is_kept(ws: Workspace) -> None:
    provider = ws.auditors_fs_provider()
    before = provider.path.read_text()

    assert provider.rebind(default_registry()) is False

    assert provider.path.read_text() == before


def test_a_custom_auditor_and_the_rest_of_the_file_are_kept(ws: Workspace) -> None:
    path = ws.auditors_fs_provider().path
    registry = yaml.safe_load(path.read_text())
    registry["auditors"]["house-rules"] = {"command": [GONE, "-m", "house.rules"], "version": "2"}
    path.write_text("# my pipeline\n" + yaml.safe_dump(registry, sort_keys=False))

    assert run_workspace_init(ws).success

    assert path.read_text().startswith("# my pipeline\n")
    assert _command(ws, "house-rules") == [GONE, "-m", "house.rules"]
    assert _command(ws) == [sys.executable, "-m", MODULE]


def test_a_command_in_another_shape_is_kept(ws: Workspace) -> None:
    path = ws.auditors_fs_provider().path
    path.write_text(_registry_text([GONE, "-m", MODULE, "--strict"]))

    assert run_workspace_init(ws).success

    assert _command(ws) == [GONE, "-m", MODULE, "--strict"]
