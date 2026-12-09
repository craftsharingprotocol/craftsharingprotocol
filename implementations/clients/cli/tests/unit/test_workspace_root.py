"""Workspace root helpers shared by startup code and ``Workspace``."""

from pathlib import Path

from csp.workspace import Workspace, default_workspace
from csp.workspace.root import default_root, logs_path


def test_default_root_is_under_the_home_directory(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    assert default_root() == tmp_path / ".csp"
    assert default_workspace().root == default_root()


def test_workspace_logs_dir_is_the_shared_logs_path(tmp_path: Path) -> None:
    assert Workspace(root=tmp_path).logs_dir == logs_path(tmp_path) == tmp_path / "logs"
