"""Independent, atomic files for local craft decline decisions."""

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from csp.io import dump_yaml_model
from csp.workspace.declines import Decline, DeclineAction, DeclineRecord, validate_decline_target
from csp.workspace.providers._io import read_yaml, resolve_dir, write_text_atomic

LOCK_TIMEOUT_SECONDS = 5.0


class DeclinesFileSystemProvider:
    """Serialize mutations of one decision while keeping unrelated decisions independent."""

    def __init__(self, vault: Path) -> None:
        self.directory = resolve_dir(vault) / "declines"

    def _directory(self, action: DeclineAction) -> Path:
        if action not in ("search", "publish"):
            raise ValueError("Decline action must be search or publish")
        path = self.directory / action
        if self.directory.is_symlink() or path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f"Declines directory must be a real directory: {path}")
        return path

    def _path(self, action: DeclineAction, target: str) -> Path:
        validate_decline_target(target)
        return self._directory(action) / (target.replace("sha256:", "sha256-", 1) + ".yml")

    @staticmethod
    def _read(path: Path) -> Decline | None:
        if path.is_symlink():
            raise ValueError(f"Decline must be a regular file: {path}")
        try:
            return Decline.model_validate(read_yaml(path))
        except FileNotFoundError:
            return None
        except ValueError as exc:
            raise ValueError(f"Invalid decline in {path}: {exc}") from exc

    @contextmanager
    def _locked(self, path: Path) -> Iterator[None]:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Keep the lock inode stable when the decision file is replaced or removed.
        with path.with_name(f".{path.name}.lock").open("a") as lock:
            deadline = monotonic() + LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting to change decline: {path}") from None
                    sleep(0.01)
            yield

    def get(self, action: DeclineAction, target: str) -> DeclineRecord | None:
        entry = self._read(self._path(action, target))
        return DeclineRecord(target, action, entry.at, entry.reason) if entry is not None else None

    def add(self, action: DeclineAction, target: str, *, at: str, reason: str | None = None) -> DeclineRecord:
        entry = Decline(at=at, reason=reason)
        path = self._path(action, target)
        with self._locked(path):
            previous = self._read(path)
            if previous is not None:
                entry = Decline(at=previous.at, reason=reason if reason is not None else previous.reason)
            if entry != previous:
                write_text_atomic(path, dump_yaml_model(entry))
        return DeclineRecord(target, action, entry.at, entry.reason)

    def remove(self, action: DeclineAction, target: str) -> bool:
        path = self._path(action, target)
        if self._read(path) is None:
            return False
        with self._locked(path):
            if self._read(path) is None:
                return False
            path.unlink(missing_ok=True)
        return True

    def list(self, action: DeclineAction | None = None) -> list[DeclineRecord]:
        actions: tuple[DeclineAction, ...] = ("search", "publish") if action is None else (action,)
        records = []
        for kind in actions:
            try:
                paths = sorted(self._directory(kind).iterdir())
            except FileNotFoundError:
                continue
            for path in paths:
                if path.suffix != ".yml":
                    continue
                target = path.stem.replace("sha256-", "sha256:", 1)
                try:
                    record = self.get(kind, target)
                except ValueError as exc:
                    raise ValueError(f"Invalid decline record {path}: {exc}") from exc
                if record is not None:
                    records.append(record)
        return sorted(records, key=lambda record: (record.action, record.target))
