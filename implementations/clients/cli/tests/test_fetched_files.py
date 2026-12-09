"""Fetched revisions stay inside dedicated, no-follow storage."""

import os

import pytest
from csp_sdk.model.documents import MAX_FILE_BYTES
from csp_sdk.model.revision import File

from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider
from tests.fetch_helpers import scratch_beside

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
DIGEST = "sha256:" + "a" * 64


def test_materialization_preserves_bytes_and_exact_modes(tmp_path):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    root = provider.materialize(ID, DIGEST, [File("tools/run.sh", b"echo safe\n", True)])
    assert provider.read_file(ID, DIGEST, "tools/run.sh") == b"echo safe\n"
    assert (root / "tools/run.sh").stat().st_mode & 0o777 == 0o700
    provider.materialize(ID, DIGEST, [File("tools/run.sh", b"echo safe\n", False)])
    assert (root / "tools/run.sh").stat().st_mode & 0o777 == 0o600
    assert not list(root.rglob(".csp-*"))
    assert provider.read_file(ID, DIGEST, "tools/run.sh", maximum=1) is None


@pytest.mark.parametrize("marker", [".git", ".hg", ".svn"])
def test_materialization_rejects_project_working_trees(tmp_path, marker):
    (tmp_path / marker).mkdir()
    with pytest.raises(ValueError, match="outside a version-controlled project"):
        FetchedFileSystemProvider(tmp_path / "workspace/fetched", scratch_beside(tmp_path / "workspace/fetched"))


def test_parent_symlink_cannot_redirect_materialization(tmp_path):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    root = provider.materialize(ID, DIGEST, [File("references/file.txt", b"safe")])
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.txt").write_bytes(b"private")
    (root / "references/file.txt").unlink()
    (root / "references").rmdir()
    (root / "references").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        provider.materialize(ID, DIGEST, [File("references/file.txt", b"attacker")])
    with pytest.raises(OSError):
        provider.read_file(ID, DIGEST, "references/file.txt")
    assert (outside / "file.txt").read_bytes() == b"private"


def test_opened_directory_cannot_be_redirected_by_a_later_swap(tmp_path, monkeypatch):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    root = provider.materialize(ID, DIGEST, [File("references/file.txt", b"safe")])
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.txt").write_bytes(b"private")
    original = os.open
    swapped = False

    def open_and_swap(path, flags, *args, **kwargs):
        nonlocal swapped
        opened = original(path, flags, *args, **kwargs)
        if path == "references" and flags & os.O_DIRECTORY and not swapped:
            swapped = True
            (root / "references").rename(root / "held")
            (root / "references").symlink_to(outside, target_is_directory=True)
        return opened

    monkeypatch.setattr(os, "open", open_and_swap)
    provider.materialize(ID, DIGEST, [File("references/file.txt", b"changed")])
    assert swapped
    assert (root / "held/file.txt").read_bytes() == b"changed"
    assert (outside / "file.txt").read_bytes() == b"private"


def test_cached_symlinks_hard_links_and_oversize_files_are_not_usable_copies(tmp_path):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    root = provider.materialize(ID, DIGEST, [File("references/file.txt", b"safe")])
    path = root / "references/file.txt"
    path.unlink()
    outside = tmp_path / "private"
    outside.write_bytes(b"private")
    path.symlink_to(outside)
    assert provider.read_file(ID, DIGEST, "references/file.txt") is None
    assert provider.read_entry(ID, DIGEST, "references/file.txt") is None
    assert provider.list_files(ID, DIGEST) == []
    path.unlink()
    os.link(outside, path)
    assert provider.read_file(ID, DIGEST, "references/file.txt") is None
    path.unlink()
    with path.open("wb") as stream:
        stream.truncate(MAX_FILE_BYTES + 1)
    assert provider.read_file(ID, DIGEST, "references/file.txt") is None


def test_release_applies_private_manifest_modes(tmp_path):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    files = {f.path: f for f in [File("tools/run.sh", b"echo safe\n", True), File("references/a.md", b"a")]}
    directory = provider.revision_dir(ID, DIGEST)
    with provider.stage(files.values()) as staged:
        provider.prepare_release(staged, files)
        provider.release(directory, staged, sorted(files))
    assert (directory / "tools/run.sh").stat().st_mode & 0o777 == 0o700
    assert (directory / "references/a.md").stat().st_mode & 0o777 == 0o600
    assert provider.read_entry(ID, DIGEST, "tools/run.sh") == files["tools/run.sh"]
    assert provider.list_files(ID, DIGEST) == ["references/a.md", "tools/run.sh"]


def test_parent_symlink_cannot_redirect_release(tmp_path):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    root = provider.materialize(ID, DIGEST, [File("references/file.txt", b"safe")])
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "references/file.txt").unlink()
    (root / "references").rmdir()
    (root / "references").symlink_to(outside, target_is_directory=True)
    files = {"references/file.txt": File("references/file.txt", b"attacker")}
    with provider.stage(files.values()) as staged:
        provider.prepare_release(staged, files)
        with pytest.raises(OSError):
            provider.release(root, staged, ["references/file.txt"])
    assert not list(outside.iterdir())


def test_lock_does_not_follow_a_planted_symlink(tmp_path):
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    (tmp_path / "fetched/.locks").mkdir(parents=True)
    target = tmp_path / "target"
    (tmp_path / "fetched/.locks" / ID).symlink_to(target)
    with pytest.raises(OSError), provider.lock(ID):
        pass
    assert not target.exists()
