"""Tests for the audit file walk in csp.workspace.providers.craft_submission_fs."""

from __future__ import annotations

from pathlib import Path

import pytest

from csp.workspace.providers.craft_submission_fs import iter_craft_files
from tests.craft_helpers import write_craft


def test_iter_craft_files_reports_external_links(tmp_path: Path) -> None:
    write_craft(tmp_path / "one")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    (tmp_path / "one" / "link.txt").symlink_to(outside)

    files = {path: (content, error) for path, content, error in iter_craft_files(tmp_path / "one")}

    assert files["link.txt"] == (None, "path-traversal")
    assert files["CRAFT.md"][1] is None


def test_iter_craft_files_reports_unreadable_files(tmp_path: Path) -> None:
    write_craft(tmp_path / "one")
    locked = tmp_path / "one" / "locked.txt"
    locked.write_text("x")
    locked.chmod(0)
    try:
        files = {path: (content, error) for path, content, error in iter_craft_files(tmp_path / "one")}
    finally:
        locked.chmod(0o600)

    assert files["locked.txt"] == (None, "unreadable")


def test_iter_craft_files_rejects_a_directory_that_escapes_its_parent(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    write_craft(outside)
    root = tmp_path / "root"
    root.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="escapes"):
        list(iter_craft_files(root / "escape"))


def test_iter_craft_files_is_empty_for_a_missing_directory(tmp_path: Path) -> None:
    assert list(iter_craft_files(tmp_path / "missing")) == []
