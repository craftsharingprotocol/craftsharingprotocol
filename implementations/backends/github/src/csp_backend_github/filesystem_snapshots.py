"""Private native CSP files, addressed by immutable Git trees and blob identities."""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

from csp_sdk.errors import InvalidParameterError, InvalidStoredDataError, PermissionDeniedError, UnavailableError
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    VerifiedContent,
    verify_content,
)
from csp_sdk.model.store import ROOT
from csp_sdk.toolbox.file_store import check_storage_path

from csp_backend_github.cache import (
    MAX_CACHE_BYTES,
    MAX_CACHE_ENTRIES,
    MAX_CACHE_ENTRY_BYTES,
    SnapshotCacheKey,
    cache_bounds,
)

SCOPE_PARTS = 3
SHA1_HEX_LENGTH = 40
TEMPORARY_GRACE_SECONDS = 60


@dataclass
class _Batch:
    files: list[tuple[tuple[str, str, str], File]] = field(default_factory=list)
    size: int = 0


class FilesystemSnapshots:
    """Materialize native files lazily; local state never establishes host access."""

    def __init__(
        self,
        directory: Path,
        *,
        max_bytes: int | None = None,
        max_entries: int | None = None,
        max_entry_bytes: int = MAX_CACHE_ENTRY_BYTES,
    ) -> None:
        self.max_bytes, self.max_entries, self.max_entry_bytes = cache_bounds(
            MAX_CACHE_BYTES if max_bytes is None else max_bytes,
            MAX_CACHE_ENTRIES if max_entries is None else max_entries,
            max_entry_bytes,
        )
        self.directory = directory.expanduser() / "snapshots"
        self._lock = RLock()
        self._batch: ContextVar[_Batch | None] = ContextVar("snapshot_write_batch", default=None)
        self._generation = 0
        self._inventory: dict[Path, tuple[int, int]] | None = None
        with self._operation():
            self._prune()

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Buffer bounded cache writes without holding a disk lock during upstream reads."""
        if self._batch.get() is not None:
            yield
            return
        pending = _Batch()
        token = self._batch.set(pending)
        try:
            yield
        finally:
            self._batch.reset(token)
            self._flush(pending)

    def _flush(self, pending: _Batch) -> None:
        if not pending.files:
            return
        with self._operation():
            for (host, repo, tree), file in pending.files:
                self._write(
                    self._scope(host, repo) / self._object(tree) / file.path,
                    file.content,
                    executable=file.executable,
                )
            self._prune()
        pending.files.clear()
        pending.size = 0

    @contextmanager
    def _operation(self) -> Iterator[None]:
        with self._lock:
            try:
                self.directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._check(self.directory.parent, directory=True)
                self.directory.mkdir(mode=0o700, exist_ok=True)
                self._check(self.directory, directory=True)
                lock = self.directory.parent / ".snapshots.lock"
                fd = os.open(lock, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
                with os.fdopen(fd, "rb") as stream:
                    self._check(lock, directory=False)
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                    try:
                        generation = os.fstat(stream.fileno()).st_mtime_ns
                        if generation != self._generation:
                            self._inventory = None
                        yield
                    except BaseException:
                        self._inventory = None
                        raise
                    finally:
                        self._generation = max(time.time_ns(), generation + 1)
                        os.utime(lock, ns=(self._generation, self._generation), follow_symlinks=False)
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            except OSError as exc:
                raise UnavailableError("native snapshot storage is unavailable") from exc
            except (CspError, ValueError, KeyError, TypeError) as exc:
                raise InvalidStoredDataError("invalid native snapshot state") from exc

    @staticmethod
    def _check(path: Path, *, directory: bool) -> os.stat_result:
        info = path.lstat()
        kind = stat.S_ISDIR if directory else stat.S_ISREG
        if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionDeniedError("snapshot paths must be private, regular and owned by the caller")
        return info

    def _path(self, relative: Path, *, create: bool = False) -> Path:
        current = self.directory
        self._check(current.parent, directory=True)
        self._check(current, directory=True)
        for part in relative.parts[:-1]:
            if part in {".", ".."}:
                raise InvalidParameterError("invalid snapshot path")
            current /= part
            if create:
                current.mkdir(mode=0o700, exist_ok=True)
            self._check(current, directory=True)
        return current / relative.name

    @staticmethod
    def _scope(host: str, repo: str) -> Path:
        parts = (host, *repo.removeprefix("repos/").split("/"))
        if len(parts) != SCOPE_PARTS or any(
            part in {".", ".."} or re.fullmatch(r"[a-z0-9_.-]+", part) is None for part in parts
        ):
            raise InvalidParameterError("invalid snapshot repository")
        return Path(*parts)

    @staticmethod
    def _object(value: str) -> str:
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) is None:
            raise InvalidParameterError("invalid Git object identity")
        return value

    def _read(self, relative: Path, *, executable: bool | None = None) -> bytes | None:
        try:
            path = self._path(relative)
            self._check(path, directory=False)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return None
                if executable is not None and bool(info.st_mode & 0o111) != executable:
                    return None
                content = stream.read(self.max_entry_bytes + 1)
            if len(content) > self.max_entry_bytes:
                return None
            os.utime(path, follow_symlinks=False)
            if self._inventory is not None:
                self._inventory[path] = time.time_ns(), len(content)
        except FileNotFoundError:
            return None
        return content

    def _write(self, relative: Path, content: bytes, *, executable: bool = False) -> None:
        if len(content) > min(self.max_entry_bytes, self.max_bytes):
            return
        path = self._path(relative, create=True)
        if path.exists() or path.is_symlink():
            self._check(path, directory=False)
        fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fchmod(stream.fileno(), 0o700 if executable else 0o600)
            Path(temporary).replace(path)
            if self._inventory is not None:
                self._inventory[path] = time.time_ns(), len(content)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def read_file(self, scope: tuple[str, str, str], path: str, identity: str, *, executable: bool) -> bytes | None:
        """Read one verified native file, reusing unchanged files from older trees."""
        check_storage_path(path)
        if not path.startswith(ROOT):
            return None
        with self._operation():
            host, repo, tree = scope
            location = self._scope(host, repo)
            root = location / self._object(tree)
            content = self._read(root / path, executable=executable)
            if content is not None and self._matches(content, identity):
                return content
            parent = self.directory / location
            if parent.exists():
                self._path(location / "state.json")
                for prior in parent.iterdir():
                    if prior.name == tree or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", prior.name) is None:
                        continue
                    content = self._read(location / prior.name / path, executable=executable)
                    if content is not None and self._matches(content, identity):
                        return content
        return None

    def read_content(self, scope: tuple[str, str, str], prefix: str, selected: str) -> VerifiedContent | None:
        """Read cached control documents only after their published digest is known."""
        check_storage_path(prefix.rstrip("/"))
        with self._operation():
            host, repo, tree = scope
            location = self._scope(host, repo)
            parent = self.directory / location
            if not parent.exists():
                return None
            self._path(location / "state.json")
            candidates = [self._object(tree), *(p.name for p in parent.iterdir() if p.name != tree)]
            for candidate in candidates:
                if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", candidate) is None:
                    continue
                files = []
                for name in (CRAFT_MANIFEST_FILENAME, CRAFT_DOCUMENT_FILENAME):
                    raw = self._read(location / candidate / (prefix + name), executable=False)
                    if raw is None:
                        break
                    files.append(File(name, raw))
                else:
                    try:
                        return verify_content(RevisionFiles(tuple(files)), selected)
                    except (IntegrityError, InvalidDataError):
                        continue
        return None

    def write_file(self, scope: tuple[str, str, str], identity: str, file: File) -> None:
        """Persist exactly one requested path with its Git identity and executable state."""
        check_storage_path(file.path)
        if not file.path.startswith(ROOT) or not self._matches(file.content, identity):
            raise InvalidStoredDataError("native file differs from its Git identity or store layout")
        if len(file.content) > min(self.max_entry_bytes, self.max_bytes):
            return
        pending = self._batch.get()
        if pending is None:
            self._flush(_Batch([(scope, file)], len(file.content)))
            return
        if pending.size + len(file.content) > self.max_bytes or len(pending.files) >= self.max_entries:
            self._flush(pending)
        pending.files.append((scope, file))
        pending.size += len(file.content)

    def read_files(self, scope: tuple[str, str, str], entries: dict[str, dict]) -> dict[str, bytes]:
        """Read current-tree native inputs under one lock, checking each Git object."""
        result = {}
        with self._operation():
            host, repo, tree = scope
            root = self._scope(host, repo) / self._object(tree)
            for path, entry in entries.items():
                check_storage_path(path)
                if not path.startswith(ROOT) or entry.get("mode") not in {"100644", "100755"}:
                    continue
                if self._inventory is not None and self.directory / root / path not in self._inventory:
                    continue
                content = self._read(root / path, executable=entry["mode"] == "100755")
                if content is not None and self._matches(content, entry["sha"]):
                    result[path] = content
        return result

    @staticmethod
    def _matches(content: bytes, identity: str) -> bool:
        raw = f"blob {len(content)}\0".encode() + content
        calculated = (
            hashlib.sha1(raw, usedforsecurity=False).hexdigest()
            if len(identity) == SHA1_HEX_LENGTH
            else hashlib.sha256(raw).hexdigest()
        )
        return calculated == identity

    def get(self, key: str) -> bytes | None:
        """Read raw native files or standard catalogs; derived objects remain in memory."""
        try:
            selected = SnapshotCacheKey.decode(key)
            if selected is None:
                return None
        except (CspError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            return None
        with self._operation():
            try:
                return self._read_snapshot(selected, key)
            except (CspError, ValueError, KeyError, TypeError):
                return None

    def _read_snapshot(self, selected: SnapshotCacheKey, key: str) -> bytes | None:
        root = self._scope(selected.host, selected.repo)
        match selected.kind:
            case "craft_catalog":
                return self._get_catalog(root / self._object(selected.identity), key)
            case "snapshot":
                return self._read(root / "state.json")
            case "freshness":
                return self._read(root / "freshness" / f"{selected.identity}.json")
            case "tree":
                tree = root / self._object(selected.identity)
                raw = self._read(tree / "tree.json")
                checksum = self._read(tree / "tree-sha256")
                return raw if raw is not None and checksum == hashlib.sha256(raw).hexdigest().encode() else None

    def _get_catalog(self, root: Path, key: str) -> bytes | None:
        binding = self._read(root / "catalog_binding.json")
        content = self._read(root / (ROOT + CRAFT_CATALOG_FILENAME))
        if binding is None or content is None:
            return None
        expected = {"key": key, "sha256": hashlib.sha256(content).hexdigest()}
        return content if json.loads(binding) == expected else None

    def put(self, key: str, data: bytes) -> None:
        """Publish complete files atomically without serialized revision bundles."""
        try:
            selected = SnapshotCacheKey.decode(key)
        except (CspError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            raise InvalidStoredDataError("invalid native snapshot state") from exc
        if selected is None:
            return
        with self._operation():
            root = self._scope(selected.host, selected.repo)
            match selected.kind:
                case "craft_catalog":
                    catalog = root / self._object(selected.identity)
                    self._write(catalog / (ROOT + CRAFT_CATALOG_FILENAME), data)
                    binding = {"key": key, "sha256": hashlib.sha256(data).hexdigest()}
                    self._write(catalog / "catalog_binding.json", json.dumps(binding).encode())
                case "snapshot":
                    self._write(root / "state.json", data)
                case "freshness":
                    self._write(root / "freshness" / f"{selected.identity}.json", data)
                case "tree":
                    tree = root / self._object(selected.identity)
                    self._write(tree / "tree.json", data)
                    self._write(tree / "tree-sha256", hashlib.sha256(data).hexdigest().encode())
            self._prune()

    def delete(self, key: str) -> None:
        """Discard the mutable hint while retaining immutable native files."""
        selected = SnapshotCacheKey.decode(key)
        if selected is None or selected.kind not in {"snapshot", "freshness"}:
            return
        name = "state.json" if selected.kind == "snapshot" else f"freshness/{selected.identity}.json"
        with self._operation(), suppress(FileNotFoundError):
            path = self._path(self._scope(selected.host, selected.repo) / name)
            path.unlink(missing_ok=True)
            if self._inventory is not None:
                self._inventory.pop(path, None)

    def _scan(self) -> dict[Path, tuple[int, int]]:
        self._check(self.directory, directory=True)
        files = {}
        for root, directories, names in os.walk(self.directory, followlinks=False):
            for name in directories:
                self._check(Path(root) / name, directory=True)
            for name in names:
                path = Path(root) / name
                try:
                    info = self._check(path, directory=False)
                    if name.startswith(".tmp-") and time.time() - info.st_mtime < TEMPORARY_GRACE_SECONDS:
                        continue
                    files[path] = info.st_mtime_ns, info.st_size
                except FileNotFoundError:
                    continue
        return files

    def _prune(self) -> None:
        if self._inventory is None:
            self._inventory = self._scan()
        size, count = sum(item[1] for item in self._inventory.values()), len(self._inventory)
        if size <= self.max_bytes and count <= self.max_entries:
            return
        for path, (_, length) in sorted(self._inventory.items(), key=lambda item: item[1][0]):
            if size <= self.max_bytes and count <= self.max_entries:
                break
            with suppress(FileNotFoundError):
                checked = self._path(path.relative_to(self.directory))
                self._check(checked, directory=False)
                checked.unlink()
            del self._inventory[path]
            size, count = size - length, count - 1
            parent = path.parent
            while parent != self.directory:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    def clear(self) -> None:
        """Remove rebuildable files while keeping the private cache directory."""
        with self._operation():
            self._check(self.directory, directory=True)
            for root, directories, files in os.walk(self.directory, topdown=False, followlinks=False):
                for name in files:
                    path = Path(root) / name
                    self._check(path, directory=False)
                    path.unlink(missing_ok=True)
                for name in directories:
                    path = Path(root) / name
                    self._check(path, directory=True)
                    path.rmdir()
            self._inventory = {}
