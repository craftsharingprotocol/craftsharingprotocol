"""Audit records stored in the vault craft state."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from csp.formats.auditors import PipelineAuditRecord
from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
DIGEST = "a" * 64
RECORD = PipelineAuditRecord(
    schema_version=1,
    audited_files={"CRAFT.md": {"sha256": "b" * 64, "executable": False}},
    auditors=[
        {
            "auditor": "security",
            "version": "1",
            "cleared": False,
            "findings": [{"file": "CRAFT.md", "severity": "critical", "category": "secret", "description": "Token"}],
            "message": "Blocked",
        }
    ],
    destinations={},
)


def _path(root: Path) -> Path:
    return root / ID / "audits" / "publication" / f"{DIGEST}.audit.yaml"


def test_a_record_round_trips(tmp_path: Path) -> None:
    state = CraftStateFileSystemProvider(tmp_path)
    state.write_audit_record(ID, DIGEST, RECORD, context="publication")
    assert _path(tmp_path).is_file()
    assert state.read_audit_record(ID, DIGEST, context="publication") == RECORD


def test_a_missing_record_counts_as_absent(tmp_path: Path) -> None:
    assert CraftStateFileSystemProvider(tmp_path).read_audit_record(ID, DIGEST, context="publication") is None


def test_a_legacy_verdict_is_ignored(tmp_path: Path) -> None:
    state = CraftStateFileSystemProvider(tmp_path)
    legacy = tmp_path / ID / "audits" / "publication" / f"{DIGEST}.yaml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('cleared: true\nfindings: []\nmessage: ""\naudited_files: {}\n')
    assert state.read_audit_record(ID, DIGEST, context="publication") is None


@pytest.mark.parametrize("content", [b"audited_files: [", b"cleared: true\n", b"\xef\xbb\xbfschema_version: 1\n"])
def test_a_corrupt_record_raises(tmp_path: Path, content: bytes) -> None:
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with pytest.raises(ValueError, match="not a valid audit record"):
        CraftStateFileSystemProvider(tmp_path).read_audit_record(ID, DIGEST, context="publication")


def test_a_symlinked_record_raises(tmp_path: Path) -> None:
    state = CraftStateFileSystemProvider(tmp_path)
    target = tmp_path / "elsewhere.yaml"
    target.write_text(yaml.safe_dump(RECORD.model_dump(mode="json", by_alias=True)))
    _path(tmp_path).parent.mkdir(parents=True)
    _path(tmp_path).symlink_to(target)
    with pytest.raises(ValueError, match="not a regular file"):
        state.read_audit_record(ID, DIGEST, context="publication")


def test_an_oversize_record_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from csp.workspace.providers import craft_state_fs

    monkeypatch.setattr(craft_state_fs, "MAX_FILE_BYTES", 64)
    with pytest.raises(ValueError, match="exceeds"):
        CraftStateFileSystemProvider(tmp_path).write_audit_record(ID, DIGEST, RECORD, context="publication")
    assert not _path(tmp_path).exists()


def test_an_invalid_content_hash_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        CraftStateFileSystemProvider(tmp_path).read_audit_record(ID, "../x", context="publication")
