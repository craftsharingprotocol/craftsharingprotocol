"""Unit tests for VersionFileSystemProvider."""

from __future__ import annotations

from pathlib import Path

from csp.workspace.providers.version_fs import VersionFileSystemProvider


def test_read_missing_returns_unknown(tmp_path: Path) -> None:
    provider = VersionFileSystemProvider(tmp_path / "absent-root")
    assert provider.read() == "unknown"


def test_write_then_read(tmp_path: Path) -> None:
    provider = VersionFileSystemProvider(tmp_path)
    provider.write("0.7.1")
    assert provider.read() == "0.7.1"


def test_read_strips_whitespace(tmp_path: Path) -> None:
    (tmp_path / ".version").write_text("  0.7.1\n\n")
    assert VersionFileSystemProvider(tmp_path).read() == "0.7.1"


def test_write_creates_parent_dirs(tmp_path: Path) -> None:
    provider = VersionFileSystemProvider(tmp_path / "new-csp-root")
    provider.write("0.7.1")
    assert provider.read() == "0.7.1"


def test_write_overwrites(tmp_path: Path) -> None:
    provider = VersionFileSystemProvider(tmp_path)
    provider.write("0.7.0")
    provider.write("0.7.1")
    assert provider.read() == "0.7.1"


def test_csp_root_version_fs_provider_factory(tmp_csp_home: Path) -> None:
    from csp.workspace import Workspace

    root = Workspace(root=tmp_csp_home)
    provider = root.version_fs_provider()
    assert isinstance(provider, VersionFileSystemProvider)
    # The fixture seeds ".version" with "0.6.4".
    assert provider.read() == "0.6.4"
