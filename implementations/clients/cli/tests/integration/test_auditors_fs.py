"""Loading the workspace auditor registry."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from csp.formats.auditors import AuditorRegistry
from csp.workspace.providers.auditors_fs import AuditorsFileSystemProvider


def test_loads_the_registry_from_the_workspace_root(tmp_path: Path) -> None:
    (tmp_path / "auditors.yml").write_text(
        "# local policy\nschema_version: 1\nauditors:\n  policy:\n    command: [bash, policy.sh]\n    version: '2'\n"
    )
    provider = AuditorsFileSystemProvider(tmp_path)
    assert provider.path == tmp_path.resolve() / "auditors.yml"
    assert provider.load().auditors["policy"].command == ["bash", "policy.sh"]


def test_a_missing_registry_is_an_error_and_is_not_created(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="auditor registry not found"):
        AuditorsFileSystemProvider(tmp_path).load()
    assert not (tmp_path / "auditors.yml").exists()


@pytest.mark.parametrize("content", ["", "null\n", "schema_version: 1\nauditors: {}\n", "auditors: [\n"])
def test_an_invalid_registry_is_an_error_and_is_left_unchanged(tmp_path: Path, content: str) -> None:
    path = tmp_path / "auditors.yml"
    path.write_text(content)
    with pytest.raises(ValueError, match="invalid auditor registry"):
        AuditorsFileSystemProvider(tmp_path).load()
    assert path.read_text() == content


def _registry(name: str = "security") -> AuditorRegistry:
    return AuditorRegistry(schema_version=1, auditors={name: {"command": ["csp-auditor"], "version": "1"}})


def test_init_creates_the_registry_once_and_keeps_later_edits(tmp_path: Path) -> None:
    provider = AuditorsFileSystemProvider(tmp_path / "workspace")
    assert provider.init(_registry()) is True
    assert provider.load() == _registry()
    edited = "# mine\nschema_version: 1\nauditors:\n  policy: {command: [bash, policy.sh], version: '2'}\n"
    provider.path.write_text(edited)
    assert provider.init(_registry()) is False
    assert provider.path.read_text() == edited
    assert sorted(path.name for path in provider.path.parent.iterdir()) == ["auditors.yml"]


@pytest.mark.parametrize("content", ["", "null\n", "schema_version: 1\nauditors: {}\n", "auditors: [\n"])
def test_init_refuses_and_keeps_an_invalid_registry(tmp_path: Path, content: str) -> None:
    provider = AuditorsFileSystemProvider(tmp_path)
    provider.path.write_text(content)
    with pytest.raises(ValueError, match="invalid auditor registry"):
        provider.init(_registry())
    assert provider.path.read_text() == content


def test_init_never_replaces_a_registry_created_concurrently(tmp_path: Path) -> None:
    provider = AuditorsFileSystemProvider(tmp_path)
    names = [f"auditor-{index}" for index in range(16)]
    with ThreadPoolExecutor(len(names)) as pool:
        created = list(pool.map(lambda name: provider.init(_registry(name)), names))
    assert created.count(True) == 1
    assert provider.load() == _registry(names[created.index(True)])
    assert sorted(path.name for path in tmp_path.iterdir()) == ["auditors.yml"]


def test_a_failed_create_leaves_no_partial_or_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "link", fail)
    with pytest.raises(OSError, match="disk full"):
        AuditorsFileSystemProvider(tmp_path).init(_registry())
    assert list(tmp_path.iterdir()) == []
