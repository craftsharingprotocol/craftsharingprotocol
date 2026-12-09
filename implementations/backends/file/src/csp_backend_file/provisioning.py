"""Create an empty store beneath a trusted directory boundary."""

import errno
import os
import shutil
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from csp_sdk.backend import StoreAudience
from csp_sdk.backend.contracts import StoreCreateResult
from csp_sdk.backend.model_errors import confirmed_rejection
from csp_sdk.backend.store import store_submission
from csp_sdk.errors import (
    AlreadyExistsError,
    BackendDetail,
    InvalidParameterError,
    OperationError,
    Resource,
    ResourceKind,
)
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File
from csp_sdk.model.store import STORE_DIR, STORE_METADATA_FILENAME, STORE_README_FILENAME, store_metadata_digest

from csp_backend_file.audience import has_acl, observe_audience
from csp_backend_file.errors import NAMESPACE, FileReason
from csp_backend_file.filesystem import FileStores, directory, portable_error
from csp_backend_file.reading import reader, store_browser_url
from csp_backend_file.transaction import make_directory, refused_write, unconfirmed, write_file

README = (
    "# Craft store\n\n"
    "This folder is a Craft Sharing Protocol (CSP) store. "
    "It stores reusable techniques as Crafts.\n\n"
    "`csp_store.json` describes the store. Published Crafts and their revisions live under `crafts/`.\n\n"
    "Learn how to discover and use Crafts in the [CSP documentation](https://craftsharingprotocol.org/).\n"
)


class FileStoreCreation:
    """Create private stores that a reader sees as absent or complete, never partial."""

    def __init__(self, stores: FileStores) -> None:
        self.stores = stores

    def create(self, store: StoreUri, metadata: bytes, store_audience: StoreAudience) -> StoreCreateResult:
        """Create an empty store at *store* holding the exact *metadata* bytes.

        The store directory is created when absent; its parent must exist. The store
        is built in a staging directory and renamed into place. An existing store is
        never merged into or replaced: that raises ``AlreadyExistsError``, including
        when another creator wins the race. An existing store that already holds the
        submitted metadata and audience scope is the result of an identical earlier
        request, so it succeeds without change. A failure before the rename changed
        nothing; a failure after it is ``Unavailable``.
        """
        with confirmed_rejection():
            if store_audience.scope != "personal":
                raise InvalidParameterError(
                    "file store creation supports only personal scope",
                    parameter="/audience",
                    backend=BackendDetail(namespace=NAMESPACE, reason=FileReason.CREATION_REQUIRES_PERSONAL_SCOPE),
                )
            store_submission(store, metadata)
            digest = store_metadata_digest(metadata)
            result = StoreCreateResult(
                store_uri=store,
                store_metadata_digest=digest,
                store_audience=store_audience,
                browser_url=store_browser_url(self.stores, store),
            )
            if not self._confirm_existing(store, digest, store_audience):
                _install_store(self.stores.path(store), metadata)
        return result

    def _confirm_existing(self, store: StoreUri, digest: str, audience: StoreAudience) -> bool:
        """Verify an identical existing store and flush the directory that links it."""
        try:
            with self.stores.open(store) as files:
                if store_metadata_digest(reader(files, store).store_metadata()) != digest:
                    return False
                if observe_audience(self.stores, store, files) != audience:
                    return False
                try:
                    os.fsync(files.parent_fd)
                except OSError as exc:
                    raise unconfirmed("store installation was not confirmed", exc) from exc
        except OperationError as exc:
            if exc.retryable:
                raise
            return False
        except OSError as exc:
            raise portable_error(exc) from exc
        return True


def _install_store(path: Path, metadata: bytes) -> None:
    stage = ".stage-" + uuid4().hex
    renamed = False
    try:
        with directory(None, str(path.parent).lstrip("/")) as parent:
            make_directory(parent, path.name)
            with directory(parent, path.name) as root:
                try:
                    _require_absent(root)
                    os.fchmod(root, 0o700)
                    if has_acl(root) is not False:
                        raise InvalidParameterError(
                            "personal scope requires a directory without additional ACL grants",
                            parameter="/audience",
                            backend=BackendDetail(
                                namespace=NAMESPACE, reason=FileReason.PERSONAL_REQUIRES_NO_EXTRA_ACL_GRANTS
                            ),
                        )
                    make_directory(root, stage)
                    with directory(root, stage) as staged:
                        write_file(staged, File(STORE_METADATA_FILENAME, metadata))
                        write_file(staged, File(STORE_README_FILENAME, README.encode()))
                        os.fsync(staged)
                    _rename(root, stage)
                    renamed = True
                    os.fsync(root)
                finally:
                    # Only this operation's unique staging directory is eligible for cleanup.
                    with suppress(OSError):
                        shutil.rmtree(stage, dir_fd=root)
    except OSError as exc:
        if renamed:
            raise unconfirmed("store installation was not confirmed", exc) from exc
        raise refused_write(exc) from exc


def _require_absent(root: int) -> None:
    """Reject a location that already holds a store or any entry named like one."""
    try:
        os.stat(STORE_DIR, dir_fd=root, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise _already_exists()


def _rename(root: int, stage: str) -> None:
    """Move the staged store into place, losing cleanly to a concurrent creator."""
    try:
        os.rename(stage, STORE_DIR, src_dir_fd=root, dst_dir_fd=root)
    except OSError as exc:
        if exc.errno in {errno.EEXIST, errno.ENOTEMPTY}:
            raise _already_exists() from exc
        raise


def _already_exists() -> AlreadyExistsError:
    return AlreadyExistsError("a store already exists at this location", resource=Resource(kind=ResourceKind.STORE))
