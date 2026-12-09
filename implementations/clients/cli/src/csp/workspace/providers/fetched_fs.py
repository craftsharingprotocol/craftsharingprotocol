"""Working copies under ``<root>/<craft_id>/revisions/<published-digest-hex>/``.

Control files are generated from backend projections. Supporting files preserve
their verified original bytes and executable states.
"""

from __future__ import annotations

import fcntl
import os
import secrets
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import Iterable

from csp_sdk.model.documents import MAX_FILE_BYTES
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import DIGEST, matches
from csp_sdk.model.identity import craft_id as validate_craft_id
from csp_sdk.model.revision import File, check_path

from csp.workspace.providers._io import resolve_dir
from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider, ScratchKind

_PROJECT_MARKERS = (".git", ".hg", ".svn")


@contextmanager
def _directory(path: Path, *, create: bool = False) -> Iterator[int]:
    """Hold a directory reached by component-wise no-follow opens."""
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise ValueError("secure revision storage requires directory-relative no-follow filesystem operations")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=current)
            child = os.open(part, flags, dir_fd=current)
            os.close(current)
            current = child
        yield current
    finally:
        os.close(current)


class FetchedFileSystemProvider:
    """File-system access to locally materialized remote craft revisions."""

    def __init__(self, root: Path, scratch: ScratchFileSystemProvider) -> None:
        self._root = resolve_dir(root)
        if any(
            (parent / marker).exists() for parent in (self._root, *self._root.parents) for marker in _PROJECT_MARKERS
        ):
            raise ValueError("fetched revisions require a dedicated directory outside a version-controlled project")
        self._scratch = scratch

    @property
    def directory(self) -> Path:
        """Root directory managed by this provider. For display and logging only."""
        return self._root

    def revision_dir(self, craft_id: str, digest: str) -> Path:
        """Working-copy path associated with one published revision."""
        try:
            validate_craft_id(craft_id)
            matches(digest, DIGEST, "revision digest")
        except CspError as exc:
            raise ValueError(str(exc)) from exc
        hex_digest = digest.removeprefix("sha256:")
        return self._root / craft_id / "revisions" / hex_digest

    def read_file(self, craft_id: str, digest: str, path: str, *, maximum: int = MAX_FILE_BYTES) -> bytes | None:
        """Return the materialized bytes at *path*, or ``None`` when no usable copy exists."""
        file = self._read(craft_id, digest, path, maximum)
        return file.content if file is not None else None

    def read_entry(self, craft_id: str, digest: str, path: str) -> File | None:
        """Return the materialized bytes and executable state of a regular file."""
        return self._read(craft_id, digest, path, MAX_FILE_BYTES)

    def _read(self, craft_id: str, digest: str, path: str, maximum: int) -> File | None:
        """Read one bounded, singly linked regular file. Anything else is not a usable copy."""
        check_path(path)
        if not 0 <= maximum <= MAX_FILE_BYTES:
            raise ValueError("invalid revision file byte limit")
        local = self.revision_dir(craft_id, digest) / path
        try:
            with _directory(local.parent) as parent:
                info = os.stat(local.name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
                    return None
                opened = os.open(local.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(opened, "rb") as stream:
                    held = os.fstat(stream.fileno())
                    if (held.st_dev, held.st_ino) != (info.st_dev, info.st_ino):
                        raise ValueError("revision file changed during reading")
                    content = stream.read(maximum + 1)
                    if len(content) != held.st_size:
                        raise ValueError("revision file changed during reading")
                    return File(path, content, bool(held.st_mode & 0o111))
        except FileNotFoundError:
            return None

    def list_files(self, craft_id: str, digest: str) -> list[str]:
        """Return every materialized regular file in the revision, relative to its directory."""
        try:
            with _directory(self.revision_dir(craft_id, digest)) as top:
                return sorted(
                    PurePosixPath(base, name).as_posix()
                    for base, _, names, fd in os.fwalk(".", dir_fd=top, follow_symlinks=False)
                    for name in names
                    if stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
                )
        except FileNotFoundError:
            return []

    def discard(self, craft_id: str, digest: str | None = None) -> None:
        """Remove the materialized copy of a deleted revision, or of every revision of a deleted craft."""
        directory = self.revision_dir(craft_id, digest) if digest is not None else self._root / craft_id
        with self.lock(craft_id):
            shutil.rmtree(directory, ignore_errors=True)

    @contextmanager
    def lock(self, craft_id: str) -> Iterator[None]:
        """Serialize changes to a Craft's fetched revisions, including deletion."""
        try:
            validate_craft_id(craft_id)
        except CspError as exc:
            raise ValueError(str(exc)) from exc
        with _directory(self._root / ".locks", create=True) as locks:
            opened = os.open(craft_id, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600, dir_fd=locks)
        with os.fdopen(opened, "ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @contextmanager
    def stage(self, files: Iterable[File]) -> Iterator[Path]:
        """Build a private audit candidate outside the fetched tree, with no executable files."""
        run = self._scratch.allocate(ScratchKind.AUDIT)
        try:
            with self._scratch.use(ScratchKind.AUDIT, run.id):
                staged = run.path / "revision"
                staged.mkdir(mode=0o700)
                try:
                    for file in files:
                        path = staged / file.path
                        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        with path.open("xb") as output:
                            output.write(file.content)
                except OSError as exc:
                    raise OSError("could not stage fetched files for audit") from exc
                yield staged
        finally:
            with suppress(OSError, ValueError):
                self._scratch.release(ScratchKind.AUDIT, run.id)

    def prepare_release(self, staged: Path, files: dict[str, File]) -> None:
        """Recheck the exact staged tree, then apply the manifest's private file modes."""
        seen = set()
        try:
            for path in staged.rglob("*"):
                mode = path.lstat().st_mode
                if stat.S_ISDIR(mode):
                    continue
                rel = path.relative_to(staged).as_posix()
                if (
                    rel not in files
                    or not stat.S_ISREG(mode)
                    or mode & 0o111
                    or path.read_bytes() != files[rel].content
                ):
                    raise RuntimeError("fetched files changed while they were being audited")
                seen.add(rel)
            if seen != files.keys():
                raise RuntimeError("fetched files changed while they were being audited")
            for file in files.values():
                (staged / file.path).chmod(0o700 if file.executable else 0o600)
        except OSError as exc:
            raise OSError("could not prepare cleared fetched files for release") from exc

    def release(self, directory: Path, staged: Path, paths: Iterable[str]) -> None:
        """Publish cleared files under the caller's Craft lock, through no-follow directory handles."""
        with _directory(directory.parent, create=True) as parent:
            try:
                os.stat(directory.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                os.replace(staged, directory.name, dst_dir_fd=parent)
                return
        for rel in paths:
            check_path(rel)
            target = directory / rel
            with _directory(target.parent, create=True) as parent:
                os.replace(staged / rel, target.name, dst_dir_fd=parent)

    def materialize(self, craft_id: str, digest: str, files: Iterable) -> Path:  # noqa: ANN001
        """Write working files into the revision directory, merging with existing content.

        *files* yields objects with ``path``, ``content`` (bytes), and
        ``executable`` (bool). Supporting bytes are verified against the manifest. New files
        join the revision so a later ``--file`` fetch lands beside the rest.
        """
        directory = self.revision_dir(craft_id, digest)
        for file in files:
            check_path(file.path)
            if len(file.content) > MAX_FILE_BYTES:
                raise ValueError("revision file exceeds the size limit")
            path = directory / file.path
            with _directory(path.parent, create=True) as parent:
                temporary = ".csp-" + secrets.token_hex(16)
                created = False
                try:
                    opened = os.open(
                        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
                    )
                    created = True
                    with os.fdopen(opened, "wb") as stream:
                        stream.write(file.content)
                        os.fchmod(stream.fileno(), 0o700 if file.executable else 0o600)
                    os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                finally:
                    if created:
                        with suppress(FileNotFoundError):
                            os.unlink(temporary, dir_fd=parent)
        return directory
