"""Craft working copies and prepared copies share one scratch run per operation."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File

from csp.formats.sharing import SharingConditions
from csp.workspace import Workspace
from csp.workspace.providers.craft_scratch_fs import (
    PREPARATION_FILE,
    CraftScratchFileSystemProvider,
    Preparation,
    WorkingCopyExistsError,
)
from csp.workspace.providers.scratch_fs import ScratchKind

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
OTHER_ID = "craft_5z3gq4mysx9j79mr9dby5grfgq"
BASE = f"csp+file:///srv/crafts#{ID}@sha256:" + "a" * 64
NEWER = f"csp+file:///srv/crafts#{ID}@sha256:" + "b" * 64
TEAM = StoreUri("csp+https://github.com/alice/team")
OTHER = StoreUri("csp+https://github.com/alice/other")
FILES = [File("CRAFT.md", b"body"), File("references/notes.md", b"notes")]


def preparation(*stores: StoreUri, source: str | None = None) -> Preparation:
    return Preparation(
        destinations={str(uri): SharingConditions(store_metadata_digest="sha256:" + "a" * 64) for uri in stores},
        source_uri=source,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "ws"


@pytest.fixture
def crafts(root: Path) -> CraftScratchFileSystemProvider:
    return Workspace(root=root).craft_scratch_fs_provider()


def _runs(root: Path) -> list[Path]:
    kind = root / ".scratch" / "crafts"
    return sorted(path for path in kind.iterdir() if path.is_dir()) if kind.exists() else []


# -- editable copies ---------------------------------------------------------------------------


def test_a_staged_copy_holds_its_files_and_its_base_apart(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    copy = crafts.stage(ID, BASE, FILES)

    assert copy.path == _runs(root)[0].resolve() / ID / "craft"
    assert (copy.path / "CRAFT.md").read_bytes() == b"body"
    assert (copy.path / "references" / "notes.md").read_bytes() == b"notes"
    assert (copy.entry / "base").read_text() == BASE + "\n"
    assert sorted(path.name for path in copy.path.iterdir()) == ["CRAFT.md", "references"]


def test_staging_an_executable_file_keeps_its_mode(crafts: CraftScratchFileSystemProvider) -> None:
    copy = crafts.stage(ID, BASE, [File("CRAFT.md", b"x"), File("scripts/run.sh", b"#!/bin/sh\n", executable=True)])

    assert (copy.path / "scripts" / "run.sh").stat().st_mode & 0o111


def test_a_second_stage_is_refused_and_names_the_existing_copy(crafts: CraftScratchFileSystemProvider) -> None:
    first = crafts.stage(ID, BASE, FILES)

    with pytest.raises(WorkingCopyExistsError, match=str(first.path)):
        crafts.stage(ID, BASE, FILES)
    with pytest.raises(WorkingCopyExistsError):
        crafts.check_free(ID)


def test_replace_discards_the_old_copy_and_its_run(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    first = crafts.stage(ID, BASE, FILES)
    (first.path / "CRAFT.md").write_text("edited")

    second = crafts.stage(ID, BASE, [File("CRAFT.md", b"fresh")], replace=True)

    assert second.run.id != first.run.id
    assert not first.run.path.exists()
    assert (second.path / "CRAFT.md").read_bytes() == b"fresh"
    assert len(_runs(root)) == 1


def test_other_crafts_stage_independently(crafts: CraftScratchFileSystemProvider) -> None:
    first = crafts.stage(ID, BASE, FILES)
    second = crafts.stage(OTHER_ID, BASE.replace(ID, OTHER_ID), FILES)

    assert first.run.id != second.run.id
    assert first.path.is_dir() and second.path.is_dir()


OTHER_PROCESS = """
import sys
from pathlib import Path
from csp_sdk.model.revision import File
from csp.workspace import Workspace

root, craft_id, base = sys.argv[1:]
crafts = Workspace(root=Path(root)).craft_scratch_fs_provider()
copy = crafts.stage(craft_id, base, [File("CRAFT.md", b"other process")])
(copy.path / "CRAFT.md").write_text("UNPUBLISHED USER EDIT")
"""


def _files_while_another_process_stages(root: Path) -> Iterator[File]:
    yield File("CRAFT.md", b"first process")
    subprocess.run([sys.executable, "-c", OTHER_PROCESS, str(root), ID, BASE], check=True)
    yield File("references/notes.md", b"notes")


def test_a_copy_staged_by_another_process_meanwhile_is_kept(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    with pytest.raises(WorkingCopyExistsError):
        crafts.stage(ID, BASE, _files_while_another_process_stages(root))

    (run,) = _runs(root)
    assert (run / ID / "craft" / "CRAFT.md").read_text() == "UNPUBLISHED USER EDIT"
    assert not (run / ID / "craft" / "references").exists()


def test_replace_discards_a_copy_staged_by_another_process(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    copy = crafts.stage(ID, BASE, _files_while_another_process_stages(root), replace=True)

    assert (copy.path / "CRAFT.md").read_bytes() == b"first process"
    assert len(_runs(root)) == 1


def test_retire_removes_a_copy_staged_from_that_revision(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    copy = crafts.stage(ID, BASE, FILES)

    assert crafts.retire(ID, "sha256:" + "a" * 64) == copy.path
    assert _runs(root) == []


def test_retire_keeps_a_copy_staged_from_another_revision(crafts: CraftScratchFileSystemProvider) -> None:
    copy = crafts.stage(ID, NEWER, FILES)

    assert crafts.retire(ID, "sha256:" + "a" * 64) is None
    assert copy.path.is_dir()


def test_retire_without_a_copy_does_nothing(crafts: CraftScratchFileSystemProvider) -> None:
    assert crafts.retire(ID, "sha256:" + "a" * 64) is None


def test_a_failed_stage_leaves_no_run_and_keeps_the_earlier_copy(
    crafts: CraftScratchFileSystemProvider, root: Path
) -> None:
    first = crafts.stage(ID, BASE, FILES)

    def broken() -> Iterator[File]:
        yield File("CRAFT.md", b"x")
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        crafts.stage(ID, BASE, broken(), replace=True)

    assert [path.name for path in _runs(root)] == [first.run.id]
    assert (first.path / "CRAFT.md").read_bytes() == b"body"


@pytest.mark.parametrize("craft_id", ["", "../escape", "craft_x", "a/b"])
def test_unsafe_ids_are_rejected(crafts: CraftScratchFileSystemProvider, craft_id: str) -> None:
    with pytest.raises(ValueError):
        crafts.stage(craft_id, BASE, FILES)


# -- prepared copies ---------------------------------------------------------------------------


def test_prepare_writes_the_copy_and_records_every_destination(
    crafts: CraftScratchFileSystemProvider, root: Path
) -> None:
    copy = crafts.prepare(ID, FILES, preparation(TEAM, OTHER, source=BASE))

    assert (copy.path / "CRAFT.md").read_bytes() == b"body"
    assert set(json.loads((copy.entry / PREPARATION_FILE).read_text())["destinations"]) == {str(TEAM), str(OTHER)}
    record = crafts.preparation_for(copy.path)
    assert record is not None and record.source_uri == BASE
    assert sorted(path.name for path in copy.entry.iterdir()) == ["craft", "preparation.json"]


def test_preparing_again_replaces_the_earlier_prepared_copy_and_forgets_its_outcomes(
    crafts: CraftScratchFileSystemProvider, root: Path
) -> None:
    first = crafts.prepare(ID, FILES, preparation(TEAM, source=BASE))
    crafts.outcome(first.path, TEAM, "published")

    second = crafts.prepare(ID, [File("CRAFT.md", b"new")], preparation(OTHER))

    assert not first.run.path.exists()
    record = crafts.preparation_for(second.path)
    assert record is not None and record.source_uri is None and record.outcomes == {}
    assert len(_runs(root)) == 1


def test_preparing_inside_an_editable_copys_run_keeps_its_base_and_replaces_its_files(
    crafts: CraftScratchFileSystemProvider, root: Path
) -> None:
    staged = crafts.stage(ID, BASE, FILES)
    (staged.path / "extra.txt").write_text("edit")

    prepared = crafts.prepare(ID, [File("CRAFT.md", b"cleaned")], preparation(TEAM), run=staged.run)

    assert prepared.run.id == staged.run.id and len(_runs(root)) == 1
    assert [path.name for path in prepared.path.iterdir()] == ["CRAFT.md"]
    assert (prepared.entry / "base").read_text() == BASE + "\n"
    assert crafts.preparation_for(prepared.path) is not None


def test_a_failed_prepare_in_an_editable_run_keeps_the_edits(
    crafts: CraftScratchFileSystemProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = crafts.stage(ID, BASE, FILES)

    def broken() -> Iterator[File]:
        yield File("CRAFT.md", b"x")
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        crafts.prepare(ID, broken(), preparation(TEAM), run=staged.run)

    assert (staged.path / "CRAFT.md").read_bytes() == b"body"
    assert sorted(path.name for path in staged.entry.iterdir()) == ["base", "craft"]
    assert crafts.preparation_for(staged.path) is None


def test_a_failed_prepare_in_a_new_run_leaves_nothing(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    def broken() -> Iterator[File]:
        yield File("CRAFT.md", b"x")
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        crafts.prepare(ID, broken(), preparation(TEAM))

    assert _runs(root) == []


def test_existing_preparation_preserves_the_approved_revision(crafts: CraftScratchFileSystemProvider) -> None:
    copy = crafts.prepare(ID, FILES, preparation(TEAM).model_copy(update={"revision": "sha256:" + "c" * 64}))

    crafts.outcome(copy.path, TEAM, "unknown")

    record = crafts.preparation_for(copy.path)
    assert record is not None and record.revision == "sha256:" + "c" * 64 and record.outcomes == {str(TEAM): "unknown"}


@pytest.mark.parametrize("content", [None, "{", '{"destinations": {}}'])
def test_a_damaged_preparation_cannot_lose_its_destination_binding(
    crafts: CraftScratchFileSystemProvider, content: str | None
) -> None:
    copy = crafts.prepare(ID, FILES, preparation(TEAM))
    record = copy.entry / PREPARATION_FILE
    if content is None:
        record.unlink()
    else:
        record.write_text(content)

    with pytest.raises(ValueError, match="preparation record is (missing|invalid)"):
        crafts.preparation_for(copy.path)
    with pytest.raises(ValueError):
        crafts.outcome(copy.path, TEAM, "published")


def test_discarding_a_preparation_keeps_the_files_as_an_editable_copy(crafts: CraftScratchFileSystemProvider) -> None:
    staged = crafts.stage(ID, BASE, FILES)
    prepared = crafts.prepare(ID, [File("CRAFT.md", b"cleaned")], preparation(TEAM), run=staged.run)

    crafts.discard_preparation(prepared)

    assert crafts.preparation_for(prepared.path) is None
    assert (prepared.path / "CRAFT.md").read_bytes() == b"cleaned"
    assert (prepared.entry / "base").is_file()


def test_an_editable_copy_has_no_preparation(crafts: CraftScratchFileSystemProvider) -> None:
    assert crafts.preparation_for(crafts.stage(ID, BASE, FILES).path) is None


def test_other_folders_have_no_preparation(crafts: CraftScratchFileSystemProvider, tmp_path: Path) -> None:
    folder = tmp_path / "elsewhere" / ID / "craft"
    folder.mkdir(parents=True)

    assert crafts.preparation_for(folder) is None
    assert crafts.copy_at(folder) is None


def test_clear_removes_the_copy_and_its_run_and_tolerates_absence(
    crafts: CraftScratchFileSystemProvider, root: Path
) -> None:
    copy = crafts.prepare(ID, FILES, preparation(TEAM))

    crafts.clear(copy)
    crafts.clear(copy)

    assert _runs(root) == []


def test_uncertain_publication_cannot_be_overwritten(crafts: CraftScratchFileSystemProvider) -> None:
    copy = crafts.prepare(ID, FILES, preparation(TEAM))
    crafts.outcome(copy.path, TEAM, "unknown")

    with pytest.raises(ValueError, match="pending publication"):
        crafts.prepare(ID, [File("CRAFT.md", b"new")], preparation(TEAM))
    assert (copy.path / "CRAFT.md").read_bytes() == b"body"

    replaced = crafts.prepare(ID, [File("CRAFT.md", b"new")], preparation(TEAM), replace_pending=True)
    assert (replaced.path / "CRAFT.md").read_bytes() == b"new"
    assert not copy.run.path.exists()


def test_a_pending_publication_of_another_craft_does_not_block(crafts: CraftScratchFileSystemProvider) -> None:
    pending = crafts.prepare(ID, FILES, preparation(TEAM))
    crafts.outcome(pending.path, TEAM, "unknown")

    assert crafts.prepare(OTHER_ID, FILES, preparation(TEAM)).path.is_dir()


def test_each_craft_keeps_its_own_prepared_copy(crafts: CraftScratchFileSystemProvider, root: Path) -> None:
    crafts.prepare(ID, FILES, preparation(TEAM))
    crafts.prepare(OTHER_ID, FILES, preparation(TEAM))

    assert len(_runs(root)) == 2


def test_the_files_of_a_run_are_never_a_craft_source_for_the_workspace(
    crafts: CraftScratchFileSystemProvider, root: Path
) -> None:
    crafts.stage(ID, BASE, FILES)

    assert not (root / "vault" / "crafts").exists()
    assert not (root / "local").exists()


def test_a_copy_outside_scratch_is_not_recognized_even_when_shaped_like_one(
    crafts: CraftScratchFileSystemProvider, tmp_path: Path
) -> None:
    forged = tmp_path / ".scratch" / "crafts" / ("a" * 16) / ID / "craft"
    forged.mkdir(parents=True)
    (forged.parent / PREPARATION_FILE).write_text("{}")

    assert crafts.copy_at(forged) is None
    assert crafts.preparation_for(forged) is None


def test_the_workspace_scratch_kind_for_crafts_lives_a_week(root: Path) -> None:
    from csp.workspace.providers.scratch_fs import KIND_LEASE_SECONDS

    assert KIND_LEASE_SECONDS[ScratchKind.CRAFTS.value] == 7 * 24 * 3600
