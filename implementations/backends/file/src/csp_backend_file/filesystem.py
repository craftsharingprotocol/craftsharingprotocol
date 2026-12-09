"""Descriptor-relative, bounded reads within trusted POSIX directory boundaries."""

import errno
import fcntl
import hashlib
import os
import stat
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import Literal

from csp_sdk.errors import (
    InvalidStoredDataError,
    NotFoundError,
    OperationError,
    PermissionDeniedError,
    Resource,
    ResourceKind,
    UnavailableError,
)
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File
from csp_sdk.model.store import ROOT, STORE_DIR
from csp_sdk.toolbox.file_store import check_storage_path

from csp_backend_file.addressing import FileAddressing
from csp_backend_file.errors import os_error, store_mode_too_open

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
TRANSIENT = frozenset(
    {
        errno.EMFILE,
        errno.ENFILE,
        errno.ENOMEM,
        errno.EIO,
        errno.EAGAIN,
        errno.EBUSY,
        errno.EINTR,
        errno.ETIMEDOUT,
        errno.ENOSPC,
        errno.EDQUOT,
        errno.ESTALE,
        errno.ENOLCK,
    }
)


def portable_error(exc: OSError) -> OperationError:
    """Classify a native failure once, for reads and writes alike."""
    if isinstance(exc, PermissionError) or exc.errno == errno.EROFS:
        return PermissionDeniedError("filesystem access denied", backend=os_error(exc))
    if isinstance(exc, FileNotFoundError):
        return InvalidStoredDataError("required store file or directory is missing", backend=os_error(exc))
    if exc.errno in TRANSIENT:
        return UnavailableError("filesystem is temporarily unable to complete the request", backend=os_error(exc))
    return InvalidStoredDataError("filesystem operation failed", backend=os_error(exc))


@contextmanager
def _filesystem_errors() -> Iterator[None]:
    """Translate the native failures of one filesystem call, never of the caller's own work."""
    try:
        yield
    except OSError as exc:
        raise portable_error(exc) from exc


@contextmanager
def directory(parent: int | None, path: str) -> Iterator[int]:
    """Open each component without following links, retaining the final descriptor."""
    if path:
        check_storage_path(path)
    current = os.dup(parent) if parent is not None else os.open("/", DIRECTORY)
    try:
        for part in path.split("/") if path else ():
            child = os.open(part, DIRECTORY, dir_fd=current)
            with suppress(OSError):
                os.close(current)
            current = child
        yield current
    finally:
        # A failed close still releases the descriptor; it must not mask the operation's own result.
        with suppress(OSError):
            os.close(current)


class StoreFiles:
    """Read files beneath a locked .csp_store directory descriptor."""

    def __init__(self, fd: int, parent_fd: int) -> None:
        self.fd = fd
        self.parent_fd = parent_fd
        self._signatures: dict[str, tuple[int, ...]] = {}

    def changed_ns(self, path: str) -> int:
        """Return the listed inode change time, which a write cannot set back."""
        return self._signatures[path][4]

    def signature(self, paths: Iterable[str]) -> str:
        """Fingerprint listed inode state without trusting a manifest's timestamp alone."""
        state = tuple((path, self._signatures[path]) for path in sorted(paths))
        return hashlib.sha256(repr(state).encode()).hexdigest()

    def read(self, path: str, maximum: int = 1048576) -> File:
        """Reject links, special files, hard links, and oversized reads before allocation."""
        check_storage_path(path)
        parent, _, name = path.rpartition("/")
        with _filesystem_errors(), directory(self.fd, parent) as fd:
            opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(opened, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
                    raise InvalidDataError(path, "expected a bounded regular file with one link")
                content = stream.read(maximum + 1)
                if len(content) != info.st_size or len(content) > maximum:
                    raise InvalidDataError(path, "file changed during read or exceeds size limit")
                return File(path, content, bool(info.st_mode & 0o111))

    def entries(self, prefix: str = "") -> dict[str, Literal["file", "directory"]]:
        """List store entries without following links or opening file contents."""
        result: dict[str, Literal["file", "directory"]] = {}

        def visit(parent: int, prefix: str) -> None:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if not prefix and entry.name.startswith(".stage-"):
                        continue
                    path = prefix + entry.name
                    is_directory = entry.is_dir(follow_symlinks=False)
                    result[ROOT + path] = "directory" if is_directory else "file"
                    info = entry.stat(follow_symlinks=False)
                    self._signatures[ROOT + path] = (
                        info.st_dev,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                        info.st_mode,
                        info.st_nlink,
                    )
                    if is_directory:
                        with directory(parent, entry.name) as child:
                            visit(child, path + "/")

        with _filesystem_errors(), ExitStack() as stack:
            if prefix:
                check_storage_path(prefix.rstrip("/"))
                try:
                    fd = stack.enter_context(directory(self.fd, prefix.rstrip("/")))
                except FileNotFoundError:
                    return {}
                visit(fd, prefix.rstrip("/") + "/")
            else:
                visit(self.fd, "")
        return dict(sorted(result.items()))


@contextmanager
def _store_directory(root: Path) -> Iterator[tuple[int, int]]:
    with ExitStack() as stack:
        try:
            fd = stack.enter_context(directory(None, str(root).lstrip("/")))
            store_fd = stack.enter_context(directory(fd, STORE_DIR))
        except (FileNotFoundError, PermissionError) as exc:
            raise NotFoundError("store is unavailable", resource=Resource(kind=ResourceKind.STORE)) from exc
        except OSError as exc:
            raise portable_error(exc) from exc
        yield store_fd, fd


class FileStores:
    """Limit store access and store search to trusted directory boundaries."""

    def __init__(self, roots: tuple[Path, ...]) -> None:
        if not roots:
            raise ValueError("register at least one search directory")
        self.addressing = FileAddressing(tuple(dict.fromkeys(root.resolve(strict=True) for root in roots)))
        if any(not root.is_dir() for root in self.addressing.roots):
            raise ValueError("search roots must be directories")

    def path(self, store: StoreUri) -> Path:
        """Locate a store within the trusted directory boundaries."""
        return self.addressing.path(store)

    @contextmanager
    def open(self, store: StoreUri, *, write: bool = False) -> Iterator[StoreFiles]:
        """Lock the stable store directory, rejecting redirects and public filesystem access."""
        root = self.path(store)
        with _store_directory(root) as (store_fd, parent_fd):
            with _filesystem_errors():
                mode = os.fstat(store_fd).st_mode
                if mode & 0o007:
                    raise PermissionDeniedError(
                        "store must restrict access to its owner and named group", backend=store_mode_too_open(mode)
                    )
                fcntl.flock(store_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            try:
                yield StoreFiles(store_fd, parent_fd)
            finally:
                # Closing the descriptor releases the lock even when an explicit unlock fails.
                with suppress(OSError):
                    fcntl.flock(store_fd, fcntl.LOCK_UN)
