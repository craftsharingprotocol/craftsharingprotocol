"""Native snapshot bytes, privacy, atomic replacement and rebuildable cache bounds."""

import fcntl
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import ANY, Mock, call

import pytest
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import File

from csp_backend_github.filesystem_snapshots import FilesystemSnapshots

TREE = "1" * 40
TEST_BUDGET = 2
SCOPE = ("github.com", "repos/alice/store", TREE)
PATH = ".csp_store/crafts/craft_example/revisions/abcd/references/example.bin"


def identity(data: bytes, algorithm: str = "sha1") -> str:
    """Calculate a Git blob identity independently of storage code."""
    return hashlib.new(algorithm, f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


def source(kind: str, value: str) -> str:
    """Use the repository's existing immutable-byte cache key shape."""
    return json.dumps((*SCOPE[:2], kind, value))


@pytest.mark.parametrize("key", [source("blob", "1" * 40), json.dumps({"kind": "revision"})])
def test_memory_only_objects_do_not_lock_disk_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    """Ignored persistent-cache keys leave filesystem storage untouched."""
    storage = FilesystemSnapshots(tmp_path)
    lock = Mock(side_effect=AssertionError("memory-only objects acquired the disk lock"))
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots.fcntl.flock", lock)
    storage.put(key, b"memory only")
    assert storage.get(key) is None
    lock.assert_not_called()


@pytest.mark.parametrize("algorithm", ["sha1", "sha256"])
@pytest.mark.parametrize("executable", [False, True])
def test_exact_native_bytes_modes_and_restarts(tmp_path: Path, algorithm: str, *, executable: bool) -> None:
    """A native file remains inspectable and retains its exact bytes after restart."""
    storage = FilesystemSnapshots(tmp_path)
    data = b"\x00\xff\r\n"
    storage.write_file(SCOPE, identity(data, algorithm), File(PATH, data, executable))
    native = tmp_path / "snapshots/github.com/alice/store" / TREE / PATH
    assert native.read_bytes() == data
    assert bool(native.stat().st_mode & 0o111) == executable
    assert native.stat().st_mode & 0o077 == 0
    assert (
        FilesystemSnapshots(tmp_path).read_file(SCOPE, PATH, identity(data, algorithm), executable=executable) == data
    )
    assert not (tmp_path / "objects.sqlite3").exists()


def test_unchanged_native_file_reused_in_new_tree(tmp_path: Path) -> None:
    """An unrelated commit can reuse immutable revision files without another download."""
    storage = FilesystemSnapshots(tmp_path)
    data = b"unchanged"
    storage.write_file(SCOPE, identity(data), File(PATH, data))
    newer = (*SCOPE[:2], "2" * 40)
    assert storage.read_file(newer, PATH, identity(data), executable=False) == data
    assert not (storage.directory / "github.com/alice/store" / newer[2] / PATH).exists()
    assert len([path for path in storage.directory.rglob("*") if path.is_file()]) == 1
    assert storage.read_file(newer, PATH, identity(b"different"), executable=False) is None


@pytest.mark.parametrize("fault", ["none", "bytes", "mode", "symlink"])
def test_bulk_native_read_checks_every_object(tmp_path: Path, fault: str) -> None:
    """A batch preserves per-file Git identity, mode and safe-path checks."""
    storage = FilesystemSnapshots(tmp_path)
    storage.write_file(SCOPE, identity(b"first"), File(PATH, b"first"))
    other = PATH + ".other"
    storage.write_file(SCOPE, identity(b"second"), File(other, b"second"))
    entries = {
        PATH: {"sha": identity(b"first"), "mode": "100644"},
        other: {"sha": identity(b"second"), "mode": "100644"},
    }
    native = storage.directory / "github.com/alice/store" / TREE / other
    if fault == "bytes":
        native.write_bytes(b"broken")
    elif fault == "mode":
        native.chmod(0o700)
    elif fault == "symlink":
        native.unlink()
        native.symlink_to(storage.directory.parent / ".snapshots.lock")
    if fault == "symlink":
        with pytest.raises(OperationError):
            storage.read_files(SCOPE, entries)
    else:
        assert storage.read_files(SCOPE, entries) == (
            {PATH: b"first", other: b"second"} if fault == "none" else {PATH: b"first"}
        )


def test_corrupt_bytes_and_modes_cannot_become_cached_evidence(tmp_path: Path) -> None:
    """A syntactically valid file still has to match its immutable source object."""
    storage = FilesystemSnapshots(tmp_path)
    storage.write_file(SCOPE, identity(b"good"), File(PATH, b"good"))
    native = storage.directory / "github.com/alice/store" / TREE / PATH
    native.write_bytes(b"evil")
    assert storage.read_file(SCOPE, PATH, identity(b"good"), executable=False) is None
    native.write_bytes(b"good")
    native.chmod(0o700)
    assert storage.read_file(SCOPE, PATH, identity(b"good"), executable=False) is None
    with pytest.raises(OperationError, match="Git identity"):
        storage.write_file(SCOPE, identity(b"good"), File(PATH, b"evil"))


def test_bulk_read_observes_another_writers_files(tmp_path: Path) -> None:
    """An empty inventory cannot hide native files subsequently added by another writer."""
    writer, reader = FilesystemSnapshots(tmp_path), FilesystemSnapshots(tmp_path)
    assert reader.read_files(SCOPE, {PATH: {"sha": identity(b"new"), "mode": "100644"}}) == {}
    writer.write_file(SCOPE, identity(b"new"), File(PATH, b"new"))
    assert reader.read_files(SCOPE, {PATH: {"sha": identity(b"new"), "mode": "100644"}}) == {PATH: b"new"}


def test_tree_hints_and_catalogs_keep_separate_binding_metadata(tmp_path: Path) -> None:
    """Sidecars bind native catalogs without changing their standard JSON shape."""
    storage = FilesystemSnapshots(tmp_path)
    tree = b'{".csp_store/csp_store.json":{"path":".csp_store/csp_store.json"}}'
    storage.put(source("tree", TREE), tree)
    storage.put(source("snapshot", "search-v1"), b'{"state":"hint"}')
    catalog_key = json.dumps(
        {"kind": "craft_catalog", "host": SCOPE[0], "store": "csp+https://github.com/alice/store", "tree": TREE}
    )
    catalog = b'{"csp_spec":"0.19.0","crafts":[]}'
    storage.put(catalog_key, catalog)
    restarted = FilesystemSnapshots(tmp_path)
    assert restarted.get(source("tree", TREE)) == tree
    assert restarted.get(catalog_key) == catalog
    assert restarted.get(source("snapshot", "search-v1")) == b'{"state":"hint"}'
    assert restarted.get(catalog_key.replace('"craft_catalog"', '"revision"')) is None
    restarted.delete(source("snapshot", "search-v1"))
    assert restarted.get(source("snapshot", "search-v1")) is None
    assert restarted.get(source("tree", TREE)) == tree
    native = storage.directory / "github.com/alice/store" / TREE / ".csp_store/crafts_catalog.json"
    assert native.read_bytes() == catalog
    native.write_bytes(b'{"csp_spec":"0.19.0","crafts":[{}]}')
    assert restarted.get(catalog_key) is None
    (native.parents[1] / "tree.json").write_bytes(b"{}")
    assert restarted.get(source("tree", TREE)) is None


@pytest.mark.parametrize("part", ["root", "host", "tree", "file"])
def test_symlinks_never_redirect_native_reads_or_writes(tmp_path: Path, part: str) -> None:
    """A cache path cannot redirect materialization to another directory or file."""
    root = tmp_path / "cache"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "sentinel"
    target.write_bytes(b"keep")
    storage = FilesystemSnapshots(root)
    relative = {"root": Path(), "host": Path("github.com"), "tree": Path("github.com/alice/store") / TREE}
    if part == "file":
        storage.write_file(SCOPE, identity(b"good"), File(PATH, b"good"))
        link = storage.directory / "github.com/alice/store" / TREE / PATH
        link.unlink()
        link.symlink_to(target)
    else:
        link = storage.directory / relative[part]
        if part == "root":
            link.rmdir()
        else:
            link.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OperationError) as error:
        storage.write_file(SCOPE, identity(b"good"), File(PATH, b"good"))
    assert error.value.code == "PermissionDenied"
    assert target.read_bytes() == b"keep"


@pytest.mark.parametrize("path", ["../escape", ".csp_store/../../escape", "/absolute", ".csp_store/file/../escape"])
def test_noncanonical_paths_rejected(tmp_path: Path, path: str) -> None:
    """Path traversal cannot escape the backend's private tree."""
    storage = FilesystemSnapshots(tmp_path)
    with pytest.raises((InvalidDataError, OperationError)):
        storage.write_file(SCOPE, identity(b"data"), File(path, b"data"))


def test_interrupted_replacement_keeps_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed rename never publishes partial bytes or removes the previous file."""
    storage = FilesystemSnapshots(tmp_path)
    storage.write_file(SCOPE, identity(b"old"), File(PATH, b"old"))
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("interrupted")))
    with pytest.raises(OperationError):
        storage.write_file(SCOPE, identity(b"new"), File(PATH, b"new"))
    assert storage.read_file(SCOPE, PATH, identity(b"old"), executable=False) == b"old"
    assert not list(storage.directory.rglob(".tmp-*"))


@pytest.mark.parametrize("budget", ["MAX_CACHE_BYTES", "MAX_CACHE_ENTRIES"])
def test_native_cache_is_bounded_and_clear_is_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: str
) -> None:
    """Native-file eviction and reset never alter neighboring files."""
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots." + budget, TEST_BUDGET)
    outside = tmp_path / "keep"
    outside.write_bytes(b"kept")
    storage = FilesystemSnapshots(tmp_path)
    for index in range(3):
        path = f".csp_store/example-{index}"
        storage.write_file(SCOPE, identity(b"x"), File(path, b"x"))
    files = [path for path in storage.directory.rglob("*") if path.is_file()]
    assert len(files) <= TEST_BUDGET
    assert sum(path.stat().st_size for path in files) <= TEST_BUDGET
    storage.clear()
    assert list(storage.directory.iterdir()) == []
    assert outside.read_bytes() == b"kept"


def test_concurrent_replacements_only_return_complete_verified_files(tmp_path: Path) -> None:
    """Atomic native-file writes remain safe across independent storage instances."""
    left, right = FilesystemSnapshots(tmp_path), FilesystemSnapshots(tmp_path)
    data = b"verified" * 100
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [
            pool.submit(storage.write_file, SCOPE, identity(data), File(PATH, data)) for storage in (left, right) * 4
        ]
        for job in jobs:
            job.result(timeout=5)
    assert left.read_file(SCOPE, PATH, identity(data), executable=False) == data


def test_independent_writers_share_the_retention_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A writer must account for files added or removed by another storage instance."""
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots.MAX_CACHE_ENTRIES", TEST_BUDGET)
    left, right = FilesystemSnapshots(tmp_path), FilesystemSnapshots(tmp_path)
    for index, storage in enumerate((left, right) * 3):
        path = f".csp_store/example-{index}"
        storage.write_file(SCOPE, identity(b"x"), File(path, b"x"))
        assert len([path for path in storage.directory.rglob("*") if path.is_file()]) <= TEST_BUDGET
    right.clear()
    left.write_file(SCOPE, identity(b"last"), File(PATH, b"last"))
    assert left.read_file(SCOPE, PATH, identity(b"last"), executable=False) == b"last"


@pytest.mark.parametrize("part", ["root", "file"])
def test_native_cache_rejects_shared_permissions(tmp_path: Path, part: str) -> None:
    """Default storage retains the same privacy requirement for directories and files."""
    storage = FilesystemSnapshots(tmp_path)
    storage.write_file(SCOPE, identity(b"private"), File(PATH, b"private"))
    path = tmp_path if part == "root" else storage.directory / "github.com/alice/store" / TREE / PATH
    path.chmod(0o755 if part == "root" else 0o644)
    with pytest.raises(OperationError) as failure:
        storage.read_file(SCOPE, PATH, identity(b"private"), executable=False)
    assert failure.value.code == "PermissionDenied"


def _process_write(directory: Path, index: int) -> None:
    from csp_backend_github import filesystem_snapshots  # noqa: PLC0415  Each process owns its quota setting.

    filesystem_snapshots.MAX_CACHE_ENTRIES = TEST_BUDGET
    storage = FilesystemSnapshots(directory)
    storage.write_file(SCOPE, identity(b"x"), File(f".csp_store/process-{index}", b"x"))


def test_processes_share_the_native_retention_budget(tmp_path: Path) -> None:
    """Independent interpreters serialize quota updates through the cache lock."""
    with ProcessPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(_process_write, tmp_path, index) for index in range(6)]
        for job in jobs:
            job.result(timeout=20)
    assert len([path for path in (tmp_path / "snapshots").rglob("*") if path.is_file()]) <= TEST_BUDGET


def test_eviction_rechecks_ancestors_before_removing_old_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale quota inventory cannot redirect deletion through a replaced directory."""
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots.MAX_CACHE_ENTRIES", 1)
    storage = FilesystemSnapshots(tmp_path / "cache")
    storage.write_file(SCOPE, identity(b"old"), File(PATH, b"old"))
    native = storage.directory / "github.com/alice/store" / TREE / PATH
    native.unlink()
    native.parent.rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / native.name
    sentinel.write_bytes(b"keep")
    native.parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OperationError) as failure:
        storage.write_file(SCOPE, identity(b"new"), File(".csp_store/newer", b"new"))
    assert failure.value.code == "PermissionDenied"
    assert sentinel.read_bytes() == b"keep"


def test_batch_shares_lock_on_completion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A materialization pays one lock and no durable flush for rebuildable objects."""
    storage = FilesystemSnapshots(tmp_path, max_entries=TEST_BUDGET)
    lock = Mock()
    flush = Mock(side_effect=AssertionError("rebuildable cache must not fsync"))
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots.fcntl.flock", lock)
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots.os.fsync", flush)
    with storage.batch():
        for number in range(TEST_BUDGET):
            storage.write_file(SCOPE, identity(b"x"), File(f".csp_store/batch-{number}", b"x"))
        lock.assert_not_called()
    assert lock.call_args_list == [call(ANY, fcntl.LOCK_EX), call(ANY, fcntl.LOCK_UN)]
    flush.assert_not_called()
    assert len([path for path in storage.directory.rglob("*") if path.is_file()]) == TEST_BUDGET


@pytest.mark.parametrize("content", [b"", b"xx"])
def test_batch_flushes_at_bounds_and_after_failure(tmp_path: Path, content: bytes) -> None:
    """Empty files obey the entry cap and an interrupted scan flushes verified inputs."""
    storage = FilesystemSnapshots(tmp_path, max_bytes=3, max_entries=TEST_BUDGET)

    def interrupted() -> None:
        with storage.batch():
            for number in range(3):
                storage.write_file(SCOPE, identity(content), File(f".csp_store/bounded-{number}", content))
            assert any(storage.directory.rglob("bounded-*"))
            storage.write_file(SCOPE, identity(b"xxxx"), File(".csp_store/oversized", b"xxxx"))
            raise ValueError("scan failed")

    with pytest.raises(ValueError, match="scan failed"):
        interrupted()
    assert storage.read_file(SCOPE, ".csp_store/bounded-2", identity(content), executable=False) == content
    assert not list(storage.directory.rglob("oversized"))


def test_default_working_set_exceeds_1024_files(tmp_path: Path) -> None:
    """A warm working set beyond the previous cliff remains fully retained."""
    storage = FilesystemSnapshots(tmp_path)
    count = 1100
    for number in range(count):
        storage.write_file(SCOPE, identity(b"x"), File(f".csp_store/file-{number}", b"x"))
    restarted = FilesystemSnapshots(tmp_path)
    assert all(
        restarted.read_file(SCOPE, f".csp_store/file-{number}", identity(b"x"), executable=False) == b"x"
        for number in range(count)
    )


def test_total_budget_and_entry_bound_are_independent(tmp_path: Path) -> None:
    """Many small objects can fill a budget without admitting an oversized object."""
    storage = FilesystemSnapshots(tmp_path, max_bytes=8, max_entries=8, max_entry_bytes=2)
    storage.write_file(SCOPE, identity(b"xx"), File(PATH, b"xx"))
    storage.write_file(SCOPE, identity(b"xxx"), File(PATH + ".large", b"xxx"))
    assert storage.read_file(SCOPE, PATH, identity(b"xx"), executable=False) == b"xx"
    assert storage.read_file(SCOPE, PATH + ".large", identity(b"xxx"), executable=False) is None


@pytest.mark.parametrize(("max_bytes", "max_entry_bytes"), [(8, 2), (2, 8)])
def test_oversized_native_file_skips_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, max_bytes: int, max_entry_bytes: int
) -> None:
    """The independent object cap rejects retention before any disk or batch work."""
    storage = FilesystemSnapshots(tmp_path, max_bytes=max_bytes, max_entries=4, max_entry_bytes=max_entry_bytes)
    operation = Mock(side_effect=AssertionError("oversized object must bypass retention"))
    monkeypatch.setattr(storage, "_operation", operation)
    storage.write_file(SCOPE, identity(b"xxx"), File(PATH, b"xxx"))
    operation.assert_not_called()
