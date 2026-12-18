"""Scratch runs are private, unique, held across commands, and swept only when abandoned."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from csp.workspace import Workspace
from csp.workspace.providers.scratch_fs import (
    LEASE_SECONDS,
    ScratchFileSystemProvider,
    ScratchKind,
    ScratchRunError,
    ScratchRunInUseError,
)


@dataclass
class MovableClock:
    seconds: float = 1_000_000.0

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.seconds, tz=timezone.utc)

    def today(self) -> date:
        return self.now().date()

    def timestamp(self) -> float:
        return self.seconds


HOLD_LOCK = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW)
fcntl.flock(fd, fcntl.LOCK_SH)
print("held", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


@pytest.fixture
def scratch(tmp_path: Path, clock: MovableClock) -> ScratchFileSystemProvider:
    return ScratchFileSystemProvider(tmp_path / ".scratch", clock)


def test_a_run_is_a_private_directory_with_lifecycle_metadata_only(
    scratch: ScratchFileSystemProvider, tmp_path: Path
) -> None:
    run = scratch.allocate(ScratchKind.FORGE)

    assert run.path == tmp_path / ".scratch" / "forge" / run.id
    assert stat.S_IMODE(run.path.stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / ".scratch").stat().st_mode) == 0o700
    assert sorted(path.name for path in run.path.iterdir()) == [".run.json", ".run.lock"]
    assert set(json.loads((run.path / ".run.json").read_text())) == {"kind", "created_at", "lease_until"}


def test_concurrent_allocations_never_share_a_run(scratch: ScratchFileSystemProvider) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        runs = list(pool.map(lambda _: scratch.allocate(ScratchKind.CRAFTS), range(40)))

    assert len({run.id for run in runs}) == 40
    assert all(run.path.is_dir() for run in runs)


def test_using_a_run_renews_its_lease_and_keeps_its_creation_time(
    scratch: ScratchFileSystemProvider, clock: MovableClock
) -> None:
    run = scratch.allocate(ScratchKind.FORGE)
    created = clock.seconds
    clock.seconds += LEASE_SECONDS - 1

    with scratch.use(ScratchKind.FORGE, run.id) as held:
        assert held == run

    record = json.loads((run.path / ".run.json").read_text())
    assert record["created_at"] == created
    assert record["lease_until"] == clock.seconds + LEASE_SECONDS


@pytest.mark.parametrize("run_id", ["../escape", "", "A" * 16, "0" * 15, "0" * 17, ".removing.x"])
def test_invalid_run_ids_are_rejected(scratch: ScratchFileSystemProvider, run_id: str) -> None:
    scratch.allocate(ScratchKind.FORGE)

    with pytest.raises(ScratchRunError), scratch.use(ScratchKind.FORGE, run_id):
        pass
    with pytest.raises(ScratchRunError):
        scratch.release(ScratchKind.FORGE, run_id)


def test_a_run_of_another_kind_or_a_missing_run_cannot_be_used(scratch: ScratchFileSystemProvider) -> None:
    run = scratch.allocate(ScratchKind.FORGE)

    with pytest.raises(ScratchRunError), scratch.use(ScratchKind.AUDIT, run.id):
        pass
    with pytest.raises(ScratchRunError), scratch.use(ScratchKind.FORGE, "0" * 16):
        pass


def test_release_removes_the_run(scratch: ScratchFileSystemProvider) -> None:
    run = scratch.allocate(ScratchKind.CANDIDATES)
    (run.path / "craft").mkdir()
    (run.path / "craft" / "CRAFT.md").write_text("draft")

    scratch.release(ScratchKind.CANDIDATES, run.id)

    assert not run.path.exists()
    assert not list(run.path.parent.iterdir())


def test_release_refuses_a_run_another_command_holds(scratch: ScratchFileSystemProvider) -> None:
    run = scratch.allocate(ScratchKind.FORGE)

    with scratch.use(ScratchKind.FORGE, run.id):
        with pytest.raises(ScratchRunInUseError):
            scratch.release(ScratchKind.FORGE, run.id)

    assert run.path.is_dir()


def test_sweep_removes_only_runs_whose_lease_has_lapsed(
    scratch: ScratchFileSystemProvider, clock: MovableClock
) -> None:
    old = scratch.allocate(ScratchKind.FORGE)
    clock.seconds += LEASE_SECONDS + 1
    fresh = scratch.allocate(ScratchKind.FORGE)

    assert not old.path.exists()
    assert fresh.path.is_dir()


def test_a_run_handed_between_commands_survives_while_each_renews_it(
    scratch: ScratchFileSystemProvider, clock: MovableClock
) -> None:
    run = scratch.allocate(ScratchKind.FORGE)
    for _ in range(3):
        clock.seconds += LEASE_SECONDS - 60
        with scratch.use(ScratchKind.FORGE, run.id):
            pass
        assert scratch.sweep() == 0

    assert run.path.is_dir()


def test_a_lapsed_run_that_a_command_holds_is_not_swept(
    scratch: ScratchFileSystemProvider, clock: MovableClock
) -> None:
    run = scratch.allocate(ScratchKind.AUDIT)
    with scratch.use(ScratchKind.AUDIT, run.id):
        clock.seconds += 10 * LEASE_SECONDS
        assert scratch.sweep() == 0

    assert run.path.is_dir()
    assert scratch.sweep() == 1


def test_a_run_abandoned_by_a_killed_process_is_swept_once_its_lease_lapses(
    scratch: ScratchFileSystemProvider, clock: MovableClock
) -> None:
    run = scratch.allocate(ScratchKind.AGENTS)
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(run.path / ".run.lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        clock.seconds += 10 * LEASE_SECONDS
        assert scratch.sweep() == 0
        assert run.path.is_dir()
    finally:
        os.kill(holder.pid, signal.SIGKILL)
        holder.wait()

    assert scratch.sweep() == 1
    assert not run.path.exists()


def test_a_run_missing_its_lease_record_lapses_by_directory_age(
    scratch: ScratchFileSystemProvider, clock: MovableClock
) -> None:
    run = scratch.allocate(ScratchKind.FORGE)
    (run.path / ".run.json").unlink()
    clock.seconds = run.path.stat().st_mtime + LEASE_SECONDS - 1
    assert scratch.sweep() == 0

    clock.seconds += 2
    assert scratch.sweep() == 1


def test_sweep_leaves_unknown_names_and_symlinks_alone(
    scratch: ScratchFileSystemProvider, clock: MovableClock, tmp_path: Path
) -> None:
    scratch.allocate(ScratchKind.FORGE)
    parent = tmp_path / ".scratch" / "forge"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (parent / ("a" * 16)).symlink_to(outside, target_is_directory=True)
    (parent / (".removing." + "b" * 16)).symlink_to(outside, target_is_directory=True)
    (parent / "notes").mkdir()
    clock.seconds += 10 * LEASE_SECONDS

    scratch.sweep()

    assert (outside / "keep.txt").read_text() == "keep"
    assert (parent / "notes").is_dir()
    assert (parent / ("a" * 16)).is_symlink()


def test_sweep_finishes_a_removal_a_crash_interrupted(scratch: ScratchFileSystemProvider, tmp_path: Path) -> None:
    run = scratch.allocate(ScratchKind.FORGE)
    interrupted = run.path.with_name(f".removing.{run.id}")
    os.replace(run.path, interrupted)

    assert scratch.sweep() == 1
    assert not interrupted.exists()


def test_sweep_removes_a_bounded_number_of_runs(scratch: ScratchFileSystemProvider, clock: MovableClock) -> None:
    runs = [scratch.allocate(ScratchKind.FORGE) for _ in range(5)]
    clock.seconds += 10 * LEASE_SECONDS

    assert scratch.sweep(ScratchKind.FORGE, limit=2) == 2
    assert sum(run.path.exists() for run in runs) == 3


def test_entries_that_are_not_runs_never_use_up_the_sweep_limit(
    scratch: ScratchFileSystemProvider, clock: MovableClock, tmp_path: Path
) -> None:
    parent = tmp_path / ".scratch" / "crafts"
    runs = [scratch.allocate(ScratchKind.CRAFTS) for _ in range(40)]
    for index in range(40):
        (parent / f".craft_{index:03d}.lock").write_text("")
    clock.seconds += 8 * 24 * 3600

    assert scratch.sweep(ScratchKind.CRAFTS) == 32
    assert scratch.sweep(ScratchKind.CRAFTS) == 8
    assert not any(run.path.exists() for run in runs)
    assert len(list(parent.glob(".craft_*.lock"))) == 40


def test_a_symlinked_kind_directory_is_refused(scratch: ScratchFileSystemProvider, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / ".scratch"
    root.mkdir(mode=0o700)
    (root / "forge").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ScratchRunError):
        scratch.allocate(ScratchKind.FORGE)

    assert not list(outside.iterdir())


def test_the_workspace_provides_the_scratch_provider_under_its_root(tmp_path: Path) -> None:
    run = Workspace(root=tmp_path).scratch_fs_provider().allocate(ScratchKind.AGENTS)

    assert run.path.parent == tmp_path / ".scratch" / "agents"


def _entry(run, name: str = "candidate") -> Path:
    entry = run.path / name
    entry.mkdir()
    (entry / "CRAFT.md").write_text("draft")
    return entry


def test_discarding_the_last_entry_releases_the_run(scratch: ScratchFileSystemProvider) -> None:
    run = scratch.allocate(ScratchKind.CRAFTS)
    entry = _entry(run)

    assert scratch.discard_entry(entry) is True

    assert not run.path.exists()


def test_discarding_the_last_candidate_keeps_the_run_until_it_is_released(
    scratch: ScratchFileSystemProvider,
) -> None:
    run = scratch.allocate(ScratchKind.CANDIDATES)
    entry = _entry(run)

    assert scratch.discard_entry(entry) is True

    assert not entry.exists()
    assert (run.path / ".run.json").is_file() and (run.path / ".run.lock").is_file()
    # A later batch can still use the same run, and releasing it removes what is left.
    later = _entry(run, "later")
    assert scratch.discard_entry(later) is True
    scratch.release(ScratchKind.CANDIDATES, run.id)
    assert not run.path.exists()


def test_discarding_one_entry_keeps_the_run_and_its_other_entries(scratch: ScratchFileSystemProvider) -> None:
    run = scratch.allocate(ScratchKind.CANDIDATES)
    first, second = _entry(run, "first"), _entry(run, "second")

    assert scratch.discard_entry(first) is True

    assert not first.exists() and second.is_dir() and run.path.is_dir()


def test_discard_leaves_anything_that_is_not_a_run_entry(scratch: ScratchFileSystemProvider, tmp_path: Path) -> None:
    run = scratch.allocate(ScratchKind.CANDIDATES)
    outside = tmp_path / "elsewhere" / "candidate"
    outside.mkdir(parents=True)
    nested = _entry(run) / "nested"
    nested.mkdir()
    untouched = [
        outside,
        nested,
        run.path,
        run.path / ".run.json",
        tmp_path / ".scratch" / "candidates",
        run.path / "missing",
    ]

    assert [scratch.discard_entry(path) for path in untouched] == [False] * len(untouched)
    assert outside.is_dir() and nested.is_dir() and (run.path / ".run.json").is_file()


def test_discard_does_not_follow_a_symlinked_entry(scratch: ScratchFileSystemProvider, tmp_path: Path) -> None:
    run = scratch.allocate(ScratchKind.CANDIDATES)
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    link = run.path / "link"
    link.symlink_to(target, target_is_directory=True)

    assert scratch.discard_entry(link) is False
    assert (target / "keep.txt").read_text() == "keep"


def test_discard_ignores_an_entry_of_a_run_that_was_never_allocated(
    scratch: ScratchFileSystemProvider, tmp_path: Path
) -> None:
    forged = tmp_path / ".scratch" / "candidates" / ("a" * 16) / "candidate"
    forged.mkdir(parents=True)

    assert scratch.discard_entry(forged) is False
    assert forged.is_dir()


def test_discard_does_not_release_a_run_another_command_holds(scratch: ScratchFileSystemProvider) -> None:
    run = scratch.allocate(ScratchKind.CRAFTS)
    entry = _entry(run)

    with scratch.use(ScratchKind.CRAFTS, run.id):
        assert scratch.discard_entry(entry) is True

    assert not entry.exists()
    assert run.path.is_dir()
