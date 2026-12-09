"""Bounded local file access for SDK store validation."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Literal
from urllib.parse import unquote_to_bytes, urlsplit

from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File


def file_store_path(store: StoreUri) -> Path:
    """Decode a local file URI once, without accepting remote hosts or traversal."""
    parsed = urlsplit(str(store))
    if store.scheme != "csp+file" or parsed.netloc:
        raise ValueError("expected a local file StoreUri without a remote host")
    parts = [os.fsdecode(unquote_to_bytes(part)) for part in parsed.path.split("/")[1:]]
    if not parts or any(part in {"", ".", ".."} or any(char in part for char in "/\\\0") for part in parts):
        raise ValueError("file StoreUri must have an absolute path without traversal or encoded separators")
    return Path("/", *parts)


class ValidationStoreFiles:
    """Record one store listing and detect changes while its files are checked.

    ``metadata_only`` records just the store metadata file, so concurrent craft writes are not changes.
    """

    def __init__(self, root: Path, craft_id: str | None = None, *, metadata_only: bool = False) -> None:
        self.root = root
        self._stats: dict[str, os.stat_result] = {}
        self._entries: dict[str, Literal["file", "directory"]] = {}
        base = root / ".csp_store"
        if any(path.is_symlink() for path in (base, root, *root.parents)):
            raise ValueError("store paths must not contain symlinks")
        if metadata_only:
            metadata = base / "csp_store.json"
            if metadata.is_symlink() or metadata.exists():
                self._record(metadata)
            return
        self._record(base)
        if craft_id is not None:
            self._record(base / "csp_store.json")
            base = base / "crafts" / craft_id
            if not base.exists():
                return
        self._walk(base)

    def _record(self, path: Path) -> None:
        relative = path.relative_to(self.root).as_posix()
        info = path.lstat()
        self._stats[relative] = info
        if not stat.S_ISDIR(info.st_mode) and not stat.S_ISREG(info.st_mode):
            raise InvalidDataError(relative, "expected a regular file or directory")
        self._entries[relative] = "directory" if stat.S_ISDIR(info.st_mode) else "file"

    def _walk(self, path: Path) -> None:
        self._record(path)
        for child in sorted(path.iterdir()):
            self._record(child)
            if child.is_dir():
                self._walk(child)

    def entries(self) -> dict[str, Literal["file", "directory"]]:
        return self._entries

    def read(self, path: str, maximum: int, expected_size: int | None = None) -> File:
        info = self._stats.get(path)
        if info is None or not stat.S_ISREG(info.st_mode):
            raise InvalidDataError(path, "required regular file is missing")
        if (
            info.st_nlink != 1
            or info.st_size > maximum
            or (expected_size is not None and info.st_size != expected_size)
        ):
            raise InvalidDataError(path, "file size or link count violates the storage contract")
        fd = os.open(self.root / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not self._same(os.fstat(stream.fileno()), info):
                raise OSError("store changed during validation; rerun against a stable store")
            raw = stream.read(maximum + 1)
        if len(raw) != info.st_size:
            raise OSError("store changed during validation; rerun against a stable store")
        return File(path, raw, bool(info.st_mode & 0o111))

    def unchanged(self) -> bool:
        """Check recorded file and directory identities, sizes, modes and timestamps."""
        return all(self._same((self.root / path).lstat(), info) for path, info in self._stats.items())

    @staticmethod
    def _same(first: os.stat_result, second: os.stat_result) -> bool:
        fields = ("st_dev", "st_ino", "st_nlink", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
        return all(getattr(first, name) == getattr(second, name) for name in fields)


def store_catalog(store: StoreUri, root: Path) -> tuple[SearchEntry, ...]:
    """Read SDK catalog entries from one stable local store snapshot."""
    from csp_sdk.toolbox.file_store import FileStoreReader

    files = ValidationStoreFiles(root)
    reader = FileStoreReader(store, files.entries, files.read)
    entries = reader.parse_catalog(reader.catalog())
    if not files.unchanged():
        raise OSError("store changed while reading its catalog")
    return entries
