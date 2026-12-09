"""Workspace health checks use native documents without starting a backend."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from csp_sdk.model.identity import CraftUri

from csp.ops.draft_store import draft_metadata
from csp.workflow.validation import validate_standard_files
from csp.workspace import Workspace
from tests.config_helpers import write_config
from tests.validation_helpers import ID, store_files


def test_absent_draft_store_does_not_initialize_workspace(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path / "workspace")
    assert list(validate_standard_files(ws)) == []
    assert not ws.root.exists()


def test_draft_store_checks_native_revision_and_saved_preferences(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    path = ws.draft_store_fs_provider().path()
    store, revisions = store_files(path, preference_keys=(None, "gateway"))
    state = ws.vault.craft_state_fs_provider()
    state.write_preferences(CraftUri(store, ID), {"undeclared": "secret-value"})

    results = list(validate_standard_files(ws))
    assert [(result.type, result.status) for result in results] == [
        ("store_metadata", "valid"),
        ("craft", "valid"),
        ("preferences", "invalid"),
    ]
    assert results[1].input == str(store) + "#" + ID
    assert results[2].issues[0].code == "undeclared_preference"
    assert "secret-value" not in repr(results)

    revision_dir = path / ".csp_store/crafts" / ID / "revisions" / revisions[1].digest.removeprefix("sha256:")
    (revision_dir / "CRAFT.md").write_text("invalid native document")
    assert any(result.type == "craft" and result.status == "invalid" for result in validate_standard_files(ws))


def test_configured_draft_store_is_checked_without_connecting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = tmp_path / "custom-store"
    store, _ = store_files(target)
    write_config(root, "config.yml", yaml.safe_dump({"draft_store": {"store_uri": str(store)}}))
    ws = Workspace(root=root)

    def unexpected_backend(*args: object, **kwargs: object) -> None:
        pytest.fail("health must not start a backend")

    monkeypatch.setattr(Workspace, "rpc_servers", unexpected_backend)
    assert all(result.status == "valid" for result in validate_standard_files(ws))


def test_initialized_draft_store_checks_empty_metadata(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    provider = ws.draft_store_fs_provider()
    metadata = provider.path() / ".csp_store/csp_store.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_bytes(draft_metadata(provider.uri(), "local/0123456789ab"))
    assert [(result.type, result.status) for result in validate_standard_files(ws)] == [("store_metadata", "valid")]
    metadata.write_text("{}")
    assert [(result.type, result.status) for result in validate_standard_files(ws)] == [("store_metadata", "invalid")]


def test_unreadable_draft_store_is_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from csp.workspace.providers.validation_store_fs import ValidationStoreFiles

    ws = Workspace(root=tmp_path)
    ws.draft_store_fs_provider().path().mkdir(parents=True)

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("cannot read draft store")

    monkeypatch.setattr(ValidationStoreFiles, "__init__", denied)
    results = list(validate_standard_files(ws))
    assert len(results) == 1
    assert results[0].status == "incomplete"
    assert results[0].issues[0].message == "cannot read draft store"


def test_workspace_file_parse_errors_are_preserved(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    target = ws.vault.stores_yml
    target.parent.mkdir(parents=True)
    target.write_text("broken: [")
    results = list(validate_standard_files(ws))
    assert len(results) == 1
    assert results[0].input == str(target)
    assert results[0].status != "valid"


def test_legacy_files_do_not_fail_native_health(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    legacy = ws.vault.root / "declined_imports.yml"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"broken: [")
    directory = ws.vault.root / "crafts" / "legacy"
    directory.mkdir(parents=True)
    for filename in ("craft.yml", "SKILL.md", "crafts_catalog.yml"):
        (directory / filename).write_text("invalid legacy file")
    assert list(validate_standard_files(ws)) == []
    assert legacy.read_bytes() == b"broken: ["


def test_unreadable_draft_store_discovery_is_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Workspace(root=tmp_path)
    target = ws.draft_store_fs_provider().path()
    original = Path.lstat

    def lstat(path: Path):
        if path == target:
            raise PermissionError("cannot inspect draft store")
        return original(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    results = list(validate_standard_files(ws))
    assert len(results) == 1
    assert results[0].status == "incomplete"
    assert results[0].issues[0].message == "cannot inspect draft store"


def test_unreadable_workspace_file_discovery_is_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Workspace(root=tmp_path)
    target = ws.vault.stores_yml
    original = Path.lstat

    def lstat(path: Path):
        if path == target:
            raise PermissionError("cannot inspect workspace file")
        return original(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    results = list(validate_standard_files(ws))
    assert len(results) == 1
    assert results[0].input == str(target)
    assert results[0].status == "incomplete"
    assert results[0].issues[0].message == "cannot inspect workspace file"
