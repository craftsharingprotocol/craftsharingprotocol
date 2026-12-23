"""Temporary run directories under the workspace scratch root.

A run is one operation's disposable working area. It spans CLI invocations: each
command that uses a run holds a shared lock for its duration and renews the run's
lease. A run is removed only when its lease has lapsed and nobody holds its lock,
so a crash leaves nothing behind for long and a live handoff between commands is
never swept.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from csp.clock import Clock
from csp.workspace.providers._io import resolve_dir, write_text_atomic

LEASE_SECONDS = 4 * 60 * 60
KIND_LEASE_SECONDS = {"crafts": 7 * 24 * 60 * 60}
SWEEP_LIMIT = 32
_RUN_ID = re.compile(r"[0-9a-f]{16}")
_REMOVING = ".removing."
_RUN_FILE = ".run.json"
_LOCK_FILE = ".run.lock"


class ScratchKind(StrEnum):
    FORGE = "forge"
    CANDIDATES = "candidates"
    CRAFTS = "crafts"
    AUDIT = "audit"
    AGENTS = "agents"


class ScratchRunError(ValueError):
    """The run is missing, invalid, or not owned by this user."""


class ScratchRunInUseError(ScratchRunError):
    """Another command holds the run."""


@dataclass(frozen=True)
class ScratchRun:
    kind: ScratchKind
    id: str
    path: Path


class ScratchFileSystemProvider:
    """Allocate, use, release and sweep run directories of each scratch kind."""

    def __init__(self, root: Path, clock: Clock, *, lease_seconds: int = LEASE_SECONDS) -> None:
        self._root = resolve_dir(root)
        self._clock = clock
        self._lease = lease_seconds

    def runs(self, kind: ScratchKind) -> list[ScratchRun]:
        """The runs of *kind*, in name order."""
        parent = self._root / kind.value
        if not self._owned(parent):
            return []
        with os.scandir(parent) as entries:
            names = sorted(entry.name for entry in entries)
        return [
            ScratchRun(kind, name, parent / name)
            for name in names
            if _RUN_ID.fullmatch(name) and self._owned(parent / name)
        ]

    def kind_dir(self, kind: ScratchKind) -> Path:
        """The private directory that holds the runs of *kind*, created when absent."""
        return self._kind_dir(kind, create=True)

    def allocate(self, kind: ScratchKind) -> ScratchRun:
        """Create a private run directory and return it. Lapsed runs of the kind are swept first."""
        self.sweep(kind)
        parent = self._kind_dir(kind, create=True)
        run_id = secrets.token_hex(8)
        run = ScratchRun(kind, run_id, parent / run_id)
        run.path.mkdir(mode=0o700)
        try:
            run.path.chmod(0o700)
            os.close(os.open(run.path / _LOCK_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            self._write_lease(run, created_at=self._clock.timestamp())
        except OSError:
            shutil.rmtree(run.path, ignore_errors=True)
            raise
        return run

    @contextmanager
    def use(self, kind: ScratchKind, run_id: str) -> Iterator[ScratchRun]:
        """Hold the run for one command and renew its lease. Raises when the run is gone."""
        run = self._run(kind, run_id)
        with self._locked(run.path, exclusive=False, blocking=True):
            if not (run.path / _RUN_FILE).is_file():
                raise ScratchRunError(f"scratch run {run_id} no longer exists")
            self._write_lease(run, created_at=self._created_at(run.path))
            yield run

    def release(self, kind: ScratchKind, run_id: str, *, missing_ok: bool = False) -> None:
        """Remove a run now. Raises when another command holds it.

        With *missing_ok*, a well-formed run id that names no run is not an error, so finishing a run that
        was already finished or swept still succeeds.
        """
        if missing_ok and _RUN_ID.fullmatch(run_id) and not os.path.lexists(self._root / kind.value / run_id):
            return
        run = self._run(kind, run_id)
        with self._locked(run.path, exclusive=True, blocking=False):
            self._remove(run.path)

    def discard_entry(self, path: Path) -> bool:
        """Remove a directory a run holds, and release the run once nothing else is left in it.

        A candidates run is the exception: it is finished explicitly and may be refilled in a later
        batch, so emptying it leaves the run (its file and lock included) in place until ``release``.

        Returns ``False`` without touching anything unless *path* is a real directory directly inside
        one of this provider's runs. A run another command holds is left for that command or a sweep.
        """
        located = self._locate_entry(path)
        if located is None:
            return False
        run, entry = located
        try:
            with self.use(run.kind, run.id):
                shutil.rmtree(entry)
                empty = not any(item.name not in (_RUN_FILE, _LOCK_FILE) for item in run.path.iterdir())
        except ScratchRunError:
            return False
        if empty and run.kind is not ScratchKind.CANDIDATES:
            try:
                self.release(run.kind, run.id)
            except ScratchRunError:
                pass
        return True

    def _locate_entry(self, path: Path) -> tuple[ScratchRun, Path] | None:
        entry = Path(os.path.abspath(path))
        run_dir, name = entry.parent, entry.name
        kind_dir = run_dir.parent
        try:
            kind = ScratchKind(kind_dir.name)
        except ValueError:
            return None
        if os.path.realpath(kind_dir) != str(self._root / kind.value) or _RUN_ID.fullmatch(run_dir.name) is None:
            return None
        try:
            if not stat.S_ISDIR(entry.lstat().st_mode) or name in (_RUN_FILE, _LOCK_FILE):
                return None
            run = self._run(kind, run_dir.name)
        except (OSError, ScratchRunError):
            return None
        return run, entry

    def sweep(self, kind: ScratchKind | None = None, *, limit: int = SWEEP_LIMIT) -> int:
        """Remove lapsed, unheld runs, at most *limit* per kind. Return the count removed.

        Only run directories and runs half removed are considered, so other entries in the kind directory,
        such as the lock files of its owner, never use up the limit.
        """
        removed = 0
        for each in [kind] if kind is not None else list(ScratchKind):
            parent = self._root / each.value
            if not parent.is_dir() or not self._owned(parent):
                continue
            with os.scandir(parent) as entries:
                names = sorted(entry.name for entry in entries if self._is_run_name(entry.name))
            swept = 0
            for name in names:
                if swept >= limit:
                    break
                swept += self._sweep_entry(parent / name)
            removed += swept
        return removed

    @staticmethod
    def _is_run_name(name: str) -> bool:
        return _RUN_ID.fullmatch(name.removeprefix(_REMOVING)) is not None

    def _sweep_entry(self, path: Path) -> int:
        if path.name.startswith(_REMOVING):
            if _RUN_ID.fullmatch(path.name.removeprefix(_REMOVING)) and self._owned(path):
                shutil.rmtree(path, ignore_errors=True)
                return 1
            return 0
        if not _RUN_ID.fullmatch(path.name) or not self._owned(path) or not self._lapsed(path):
            return 0
        try:
            with self._locked(path, exclusive=True, blocking=False):
                if not self._lapsed(path):
                    return 0
                self._remove(path)
        except ScratchRunError:
            return 0
        return 1

    def _remove(self, path: Path) -> None:
        removing = path.with_name(f"{_REMOVING}{path.name}")
        os.replace(path, removing)
        shutil.rmtree(removing, ignore_errors=True)

    def _lapsed(self, path: Path) -> bool:
        try:
            until = float(json.loads((path / _RUN_FILE).read_text(encoding="utf-8"))["lease_until"])
        except (OSError, ValueError, KeyError, TypeError):
            try:
                until = path.lstat().st_mtime + self._lease_for(path.parent.name)
            except OSError:
                return False
        return until < self._clock.timestamp()

    def _lease_for(self, kind: str) -> float:
        return KIND_LEASE_SECONDS.get(kind, self._lease)

    def _created_at(self, path: Path) -> float:
        try:
            return float(json.loads((path / _RUN_FILE).read_text(encoding="utf-8"))["created_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return self._clock.timestamp()

    def _write_lease(self, run: ScratchRun, *, created_at: float) -> None:
        record = {
            "kind": run.kind.value,
            "created_at": created_at,
            "lease_until": self._clock.timestamp() + self._lease_for(run.kind.value),
        }
        write_text_atomic(run.path / _RUN_FILE, json.dumps(record))

    @contextmanager
    def _locked(self, path: Path, *, exclusive: bool, blocking: bool) -> Iterator[None]:
        try:
            fd = os.open(path / _LOCK_FILE, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise ScratchRunError(f"scratch run {path.name} no longer exists") from exc
        try:
            operation = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB)
            try:
                fcntl.flock(fd, operation)
            except BlockingIOError as exc:
                raise ScratchRunInUseError(f"scratch run {path.name} is in use") from exc
            yield
        finally:
            os.close(fd)

    def _run(self, kind: ScratchKind, run_id: str) -> ScratchRun:
        if not _RUN_ID.fullmatch(run_id):
            raise ScratchRunError(f"invalid scratch run id: {run_id!r}")
        path = self._kind_dir(kind, create=False) / run_id
        if not self._owned(path):
            raise ScratchRunError(f"scratch run {run_id} does not exist")
        return ScratchRun(kind, run_id, path)

    def _kind_dir(self, kind: ScratchKind, *, create: bool) -> Path:
        parent = self._root / kind.value
        if create:
            self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent.mkdir(mode=0o700, exist_ok=True)
            self._root.chmod(0o700)
            parent.chmod(0o700)
        if not self._owned(parent):
            raise ScratchRunError(f"scratch directory {kind.value} is not a private directory")
        return parent

    @staticmethod
    def _owned(path: Path) -> bool:
        try:
            info = path.lstat()
        except OSError:
            return False
        return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
