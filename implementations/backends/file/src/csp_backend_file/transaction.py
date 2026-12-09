"""Durable staging and atomic publication under the caller's exclusive store lock."""

import errno
import os
import shutil
from contextlib import suppress
from uuid import uuid4

from csp_sdk.errors import OperationError, ReadOnlyError, UnavailableError
from csp_sdk.model import CraftIndex, CraftTombstone
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import File, RevisionFiles
from csp_sdk.model.store import CRAFTS_DIR, REVISIONS_DIR

from csp_backend_file.errors import os_error
from csp_backend_file.filesystem import StoreFiles, directory, portable_error


def refused_write(exc: OSError) -> OperationError:
    """Classify a write failure that happened before anything became visible."""
    if exc.errno == errno.EROFS:
        return ReadOnlyError("store is on a read-only filesystem", backend=os_error(exc))
    return portable_error(exc)


def unconfirmed(message: str, exc: OSError) -> UnavailableError:
    """Report a write failure after the change may have become visible; the identical request may be sent again."""
    return UnavailableError(message, backend=os_error(exc))


def make_directory(parent: int, name: str) -> None:
    """Create a group-inheriting directory or validate an existing directory without links."""
    with suppress(FileExistsError):
        os.mkdir(name, 0o770, dir_fd=parent)
        with directory(parent, name) as fd:
            os.fchown(fd, -1, os.fstat(parent).st_gid)
            os.fchmod(fd, 0o2770)
            os.fsync(fd)
        os.fsync(parent)


def write_file(parent: int, file: File) -> None:
    """Write a new file exclusively and flush its bytes before returning."""
    parts = file.path.split("/")
    fd = os.dup(parent)
    try:
        for part in parts[:-1]:
            make_directory(fd, part)
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        opened = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(opened, "wb") as stream:
            os.fchown(stream.fileno(), -1, os.fstat(fd).st_gid)
            os.fchmod(stream.fileno(), 0o770 if file.executable else 0o660)
            stream.write(file.content)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)


def remove(files: StoreFiles, tombstone: CraftTombstone, *, already_deleted: bool = False) -> None:
    """Install the tombstone and remove every revision file."""
    _replace_and_remove(files, tombstone.id, tombstone.raw, REVISIONS_DIR, already_deleted=already_deleted)


def remove_revision(files: StoreFiles, index: CraftIndex, digest: str, *, already_deleted: bool = False) -> None:
    """Mark one revision deleted and remove its files."""
    doomed = REVISIONS_DIR + "/" + digest.removeprefix("sha256:")
    _replace_and_remove(files, index.id, index.raw, doomed, already_deleted=already_deleted)


def _remove_payload(target: int, doomed: str) -> None:
    try:
        with suppress(FileNotFoundError):
            shutil.rmtree(doomed, dir_fd=target)
        os.fsync(target)
    except OSError as exc:
        raise unconfirmed("deletion was recorded but revision file cleanup failed", exc) from exc


def _replace_and_remove(files: StoreFiles, identity: str, raw: bytes, doomed: str, *, already_deleted: bool) -> None:
    if already_deleted:
        with directory(files.fd, CRAFTS_DIR) as crafts, directory(crafts, identity) as target:
            _remove_payload(target, doomed)
        return
    stage = ".stage-" + uuid4().hex
    published = False
    try:
        make_directory(files.fd, stage)
        with suppress(FileNotFoundError):
            os.unlink(CRAFT_CATALOG_FILENAME, dir_fd=files.fd)
            os.fsync(files.fd)
        with directory(files.fd, stage) as staged, directory(files.fd, CRAFTS_DIR) as crafts:
            write_file(staged, File(CRAFT_INDEX_FILENAME, raw))
            with directory(crafts, identity) as target:
                published = True
                os.replace(CRAFT_INDEX_FILENAME, CRAFT_INDEX_FILENAME, src_dir_fd=staged, dst_dir_fd=target)
                os.fsync(target)
                _remove_payload(target, doomed)
            os.fsync(files.fd)
    except OSError as exc:
        if published:
            raise unconfirmed("index replacement was not confirmed", exc) from exc
        raise refused_write(exc) from exc
    finally:
        with suppress(OSError):
            shutil.rmtree(stage, dir_fd=files.fd)


def commit(files: StoreFiles, index: CraftIndex, revision: RevisionFiles | None, *, create: bool) -> None:
    """Install immutable bytes before atomically exposing the complete authoritative index."""
    stage = ".stage-" + uuid4().hex
    published = False
    digest = index.default_revision_digest.removeprefix("sha256:")
    try:
        make_directory(files.fd, CRAFTS_DIR)
        make_directory(files.fd, stage)
        with suppress(FileNotFoundError):
            os.unlink(CRAFT_CATALOG_FILENAME, dir_fd=files.fd)
            os.fsync(files.fd)
        with directory(files.fd, stage) as staged, directory(files.fd, CRAFTS_DIR) as crafts:
            if revision is not None:
                make_directory(staged, REVISIONS_DIR)
                with directory(staged, REVISIONS_DIR) as revisions:
                    make_directory(revisions, digest)
                with directory(staged, REVISIONS_DIR + "/" + digest) as target:
                    for file in revision.files:
                        write_file(target, file)
            write_file(staged, File(CRAFT_INDEX_FILENAME, index.raw))
            if create:
                published = True
                os.rename(stage, index.id, src_dir_fd=files.fd, dst_dir_fd=crafts)
                os.fsync(crafts)
            else:
                with directory(crafts, index.id) as target:
                    if revision is not None:
                        with directory(staged, REVISIONS_DIR) as source, directory(target, REVISIONS_DIR) as revisions:
                            os.rename(digest, digest, src_dir_fd=source, dst_dir_fd=revisions)
                            os.fsync(revisions)
                    published = True
                    os.replace(CRAFT_INDEX_FILENAME, CRAFT_INDEX_FILENAME, src_dir_fd=staged, dst_dir_fd=target)
                    os.fsync(target)
            os.fsync(files.fd)
    except OSError as exc:
        if published:
            raise unconfirmed("index replacement was not confirmed", exc) from exc
        raise refused_write(exc) from exc
    finally:
        # Only this operation's unique staging directory is eligible for cleanup.
        with suppress(OSError):
            shutil.rmtree(stage, dir_fd=files.fd)
