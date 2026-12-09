"""Atomic records and concurrent mutations through the production decline provider."""

import multiprocessing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from csp.workflow.declines import set_declined
from csp.workspace import Workspace
from csp.workspace.providers.declines_fs import DeclinesFileSystemProvider
from tests.decline_helpers import DIGEST, ID, decline_path
from tests.fakes import FixedClock

STAMP = "2026-11-05T01:00:00.000Z"


def _writer(root, index, barrier, results):
    moment = datetime(2026, 11, 5, 1, tzinfo=timezone.utc) + timedelta(seconds=index)
    ws = Workspace(root=Path(root), clock=FixedClock(moment))
    barrier.wait(timeout=20)
    set_declined(ws, ID, declined=True, action="search", reason="Remember this" if index == 0 else None)
    for action in ("search", "publish"):
        set_declined(ws, f"sha256:{index:064x}", declined=True, action=action, reason=f"Writer {index}")
    set_declined(ws, f"sha256:{index + 100:064x}", declined=False, action="publish")
    record = ws.vault.declines_fs_provider().get("search", ID)
    assert record is not None
    results.put(record.at)


def _blocked_writer(root, entered, release):
    import csp.workspace.providers.declines_fs as storage

    write = storage.write_text_atomic

    def blocked(path, text):
        entered.set()
        if not release.wait(timeout=20):
            raise TimeoutError("Test did not release the blocked record writer")
        write(path, text)

    storage.write_text_atomic = blocked
    set_declined(Workspace(root=Path(root)), ID, declined=True, action="search")


def _independent_writer(root):
    ws = Workspace(root=Path(root))
    set_declined(ws, DIGEST, declined=True, action="search")
    set_declined(ws, ID, declined=True, action="publish")


def _stop(processes):
    for process in processes:
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)


def test_multiprocess_writers_preserve_independent_changes_and_shared_metadata(tmp_path):
    context = multiprocessing.get_context("spawn")
    count = 8
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    for index in range(count):
        provider.add("publish", f"sha256:{index + 100:064x}", at=STAMP)
    barrier = context.Barrier(count)
    results = context.Queue()
    processes = [
        context.Process(target=_writer, args=(str(tmp_path), index, barrier, results)) for index in range(count)
    ]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=30)
            assert process.exitcode == 0, f"Decline writer failed or timed out: {process.exitcode}"
        stamps = [results.get(timeout=5) for _ in processes]
    finally:
        _stop(processes)
        results.close()
    records = provider.list()
    assert {(r.action, r.target) for r in records} == {("search", ID)} | {
        (action, f"sha256:{index:064x}") for index in range(count) for action in ("search", "publish")
    }
    shared = provider.get("search", ID)
    assert shared is not None
    assert shared.reason == "Remember this"
    assert set(stamps) == {shared.at}


def test_a_blocked_record_times_out_without_blocking_other_targets_or_actions(tmp_path, monkeypatch):
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    holder = context.Process(target=_blocked_writer, args=(str(tmp_path), entered, release))
    other = context.Process(target=_independent_writer, args=(str(tmp_path),))
    holder.start()
    try:
        assert entered.wait(timeout=10), "Writer did not reach its atomic write"
        monkeypatch.setattr("csp.workspace.providers.declines_fs.LOCK_TIMEOUT_SECONDS", 0)
        with pytest.raises(TimeoutError, match="Timed out waiting to change decline"):
            Workspace(root=tmp_path).vault.declines_fs_provider().add("search", ID, at=STAMP)
        other.start()
        other.join(timeout=10)
        assert other.exitcode == 0, "Unrelated ws waited for a blocked record"
    finally:
        release.set()
        holder.join(timeout=10)
        _stop([holder, other] if other.pid is not None else [holder])
    assert holder.exitcode == 0
    assert len(Workspace(root=tmp_path).vault.declines_fs_provider().list()) == 3


def test_an_interrupted_writer_releases_its_record_lock(tmp_path):
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    process = context.Process(target=_blocked_writer, args=(str(tmp_path), entered, release))
    process.start()
    try:
        assert entered.wait(timeout=10), "Writer did not reach its atomic write"
    finally:
        _stop([process])
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    assert provider.get("search", ID) is None
    assert provider.add("search", ID, at=STAMP, reason="Try again").reason == "Try again"


@pytest.mark.parametrize("action", ["search", "publish"])
@pytest.mark.parametrize("target", [ID, DIGEST])
def test_record_layout_and_exact_removal(tmp_path, action, target):
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    provider.add(action, target, at=STAMP, reason="Keep this decision")
    path = decline_path(tmp_path, target, action)
    assert yaml.safe_load(path.read_text()) == {"at": STAMP, "reason": "Keep this decision"}
    assert not (tmp_path / "vault" / "declined_imports.yml").exists()
    assert provider.remove(action, target)
    assert not provider.remove(action, target)
    assert provider.list() == []


def test_failed_atomic_write_preserves_the_previous_decision(tmp_path, monkeypatch):
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    provider.add("search", ID, at=STAMP, reason="Original")

    def fail(*args):
        raise OSError("Simulated replacement failure")

    monkeypatch.setattr("csp.workspace.providers._io.os.replace", fail)
    with pytest.raises(OSError, match="replacement failure"):
        provider.add("search", ID, at=STAMP, reason="Replacement")
    record = provider.get("search", ID)
    assert record is not None and record.reason == "Original"
    assert not list(decline_path(tmp_path).parent.glob("*.tmp*"))


def test_listing_tolerates_a_concurrent_removal(tmp_path, monkeypatch):
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    for target in (ID, DIGEST):
        provider.add("search", target, at=STAMP)
    get = provider.get

    def remove_before_read(action, target):
        if target == ID:
            provider.remove(action, target)
        return get(action, target)

    monkeypatch.setattr(provider, "get", remove_before_read)
    assert [r.target for r in provider.list("search")] == [DIGEST]


@pytest.mark.parametrize("filename", ["invalid.yml", "sha256-short.yml", "craft_../../outside.yml"])
def test_invalid_target_cannot_write_outside_the_records_directory(tmp_path, filename):
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    with pytest.raises(ValueError):
        provider.add("search", filename.removesuffix(".yml"), at=STAMP)
    assert not tmp_path.joinpath("vault").exists()


def test_invalid_saved_filename_fails_listing(tmp_path):
    path = decline_path(tmp_path).with_name("invalid.yml")
    path.parent.mkdir(parents=True)
    path.write_text(f"at: '{STAMP}'\n")
    with pytest.raises(ValueError, match="decline target"):
        Workspace(root=tmp_path).vault.declines_fs_provider().list()


def test_listing_does_not_hide_directory_read_errors(tmp_path, monkeypatch):
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()

    def fail(*args):
        raise PermissionError("Declines directory is unreadable")

    monkeypatch.setattr(Path, "iterdir", fail)
    with pytest.raises(PermissionError, match="unreadable"):
        provider.list()


def test_symlinked_record_is_rejected_without_changing_its_target(tmp_path):
    outside = tmp_path / "outside.yml"
    outside.write_text(f"at: '{STAMP}'\n")
    path = decline_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.symlink_to(outside)
    provider = Workspace(root=tmp_path).vault.declines_fs_provider()
    for operation in (
        lambda: provider.add("search", ID, at=STAMP),
        lambda: provider.remove("search", ID),
        provider.list,
    ):
        with pytest.raises(ValueError, match="regular file"):
            operation()
    assert outside.read_text() == f"at: '{STAMP}'\n"


@pytest.mark.parametrize("action", ["", "use", "../search"])
def test_invalid_actions_leave_no_state(tmp_path, action):
    provider = DeclinesFileSystemProvider(tmp_path)
    for operation in (
        lambda: provider.add(action, ID, at=STAMP),
        lambda: provider.remove(action, ID),
        lambda: provider.list(action),
    ):
        with pytest.raises(ValueError, match="action"):
            operation()
    assert not tmp_path.joinpath("declines").exists()
