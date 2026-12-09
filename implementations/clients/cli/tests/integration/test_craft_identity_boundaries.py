"""Workspace paths accept canonical SDK identities before reading or writing files."""

from pathlib import Path

import pytest

from csp.clock import SystemClock
from csp.formats.auditors import PipelineAuditRecord
from csp.workspace.providers.craft_scratch_fs import CraftScratchFileSystemProvider
from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider
from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider
from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider
from tests.fetch_helpers import scratch_beside

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
HEX = "a" * 64
DIGEST = "sha256:" + HEX
RECORD = PipelineAuditRecord(
    schema_version=1,
    audited_files={"CRAFT.md": {"sha256": HEX, "executable": False}},
    auditors=[{"auditor": "security", "version": "1", "cleared": True, "findings": [], "message": ""}],
    destinations={},
)


@pytest.mark.parametrize("identity", ["..", "../escape", "craft_x", "ordinary-name", ID + "\n"])
@pytest.mark.parametrize("provider", ["fetched", "state", "staging"])
def test_noncanonical_craft_ids_are_rejected_before_filesystem_access(
    tmp_path: Path, identity: str, provider: str
) -> None:
    root = tmp_path / "local"
    with pytest.raises(ValueError):
        if provider == "fetched":
            FetchedFileSystemProvider(root, scratch_beside(root)).revision_dir(identity, DIGEST)
        elif provider == "state":
            CraftStateFileSystemProvider(root).has_audit_records(identity)
        else:
            CraftScratchFileSystemProvider(ScratchFileSystemProvider(root, SystemClock())).check_free(identity)
    assert not root.exists()


@pytest.mark.parametrize("digest", [HEX, "sha512:" + HEX, DIGEST + "\n", "sha256:" + "A" * 64])
def test_fetched_revisions_require_a_canonical_digest(tmp_path: Path, digest: str) -> None:
    with pytest.raises(ValueError):
        FetchedFileSystemProvider(tmp_path, scratch_beside(tmp_path)).revision_dir(ID, digest)


@pytest.mark.parametrize("content_hash", ["../escape", HEX + "\n", DIGEST, "A" * 64])
def test_audit_records_validate_the_hash_before_reading_or_writing(tmp_path: Path, content_hash: str) -> None:
    state = CraftStateFileSystemProvider(tmp_path)
    with pytest.raises(ValueError):
        state.read_audit_record(ID, content_hash, context="publication")
    with pytest.raises(ValueError):
        state.write_audit_record(ID, content_hash, RECORD, context="publication")
    assert list(tmp_path.iterdir()) == []


def test_canonical_values_keep_existing_workspace_paths(tmp_path: Path) -> None:
    assert (
        FetchedFileSystemProvider(tmp_path, scratch_beside(tmp_path)).revision_dir(ID, DIGEST)
        == tmp_path / ID / "revisions" / HEX
    )
    state = CraftStateFileSystemProvider(tmp_path)
    state.write_audit_record(ID, HEX, RECORD, context="publication")
    assert state.read_audit_record(ID, HEX, context="publication") == RECORD
    assert (tmp_path / ID / "audits" / "publication" / f"{HEX}.audit.yaml").is_file()
