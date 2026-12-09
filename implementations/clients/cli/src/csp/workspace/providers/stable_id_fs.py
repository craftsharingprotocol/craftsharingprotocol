"""StableIdFileSystemProvider: file-system access layer for one generated id persisted in a single file."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path


class StableIdFileSystemProvider:
    """Resolves one stable generated id persisted at *path*.

    Two different situations reach the same ``FileExistsError``, and they need
    opposite handling:

    - The file holds a **valid** id, so another process won the create race.
      Return that id and write nothing. Overwriting would hand two processes two
      different identities for one install.
    - The file holds an **invalid** value, whether corrupt or hand-edited. Replace
      it atomically. Returning an unpersisted id instead would leave the bad value
      on disk and mint a fresh id on every subsequent call, so the identifier would
      never be stable.
    """

    def __init__(self, path: Path, pattern: re.Pattern[str], mint: Callable[[], str]) -> None:
        self._path = path
        self._pattern = pattern
        self._mint = mint

    def resolve(self, *, require_persistence: bool = False) -> str:
        cached = self._read_cached()
        if cached:
            return cached

        value = self._mint()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._create_exclusive(value)
        except FileExistsError:
            cached = self._read_cached()
            if cached:
                return cached
            return self._replace(value, require_persistence=require_persistence)
        except OSError:
            if require_persistence:
                raise
            return value
        return value

    def _create_exclusive(self, value: str) -> None:
        """Create the file with its content already written, in one atomic step.

        Writes a sibling temp file first, then hard-links it into place with
        ``os.link``, which fails with ``FileExistsError`` if the target already
        exists -- the same exclusivity ``O_CREAT | O_EXCL`` gives an ``open()``
        call, but here the linked-in file is always fully written.

        That matters because ``open(O_CREAT | O_EXCL)`` followed by a separate
        write leaves a window where the file exists but is still empty. A
        second process losing the create race in that window would read an
        empty file, mistake it for corrupt, and overwrite a first process's
        not-yet-written id with its own -- a benign race misdiagnosed as
        corruption. Writing before linking closes that window: the file is
        either fully written or not present at all, never caught in between.
        """
        temp_path = self._write_temp(value)
        try:
            os.link(temp_path, self._path)
        finally:
            temp_path.unlink(missing_ok=True)

    def _replace(self, value: str, *, require_persistence: bool) -> str:
        """Atomically overwrite a file whose contents are not a valid id.

        Written to a sibling temp file and renamed, so a reader never observes a
        torn value. Re-checks under the rename in case a concurrent process
        repaired it first, in which case that id wins.
        """
        try:
            temp_path = self._write_temp(value)
            cached = self._read_cached()
            if cached:
                temp_path.unlink(missing_ok=True)
                return cached
            os.replace(temp_path, self._path)
        except OSError:
            if require_persistence:
                raise
            return value
        return value

    def _write_temp(self, value: str) -> Path:
        """Write *value* to a new sibling temp file and return its path."""
        with tempfile.NamedTemporaryFile("w", dir=self._path.parent, delete=False, encoding="utf-8") as stream:
            stream.write(value)
            temp_path = Path(stream.name)
        temp_path.chmod(0o600)
        return temp_path

    def _read_cached(self) -> str | None:
        try:
            value = self._path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return value if self._pattern.fullmatch(value) else None
