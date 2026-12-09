"""Publication history, atomicity, lifecycle state, and process-level concurrency."""

import errno
import fcntl
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from csp_sdk.backend import CraftListRequest, LifecycleChange, LifecycleClear, ResolveResult, StoreAddressing
from csp_sdk.client import Client, MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.errors import BackendDetail, ErrorAction, OperationError, RevokedError
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from csp_sdk.model.revision import File, digest
from helpers import ID, OTHER_ID, STAMP, USER_URI, bundle, install, metadata_change, raises_cause, seed, selected

from csp_backend_file import filesystem, transaction
from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import StoreFiles

PUBLIC_USER_URI = "github.com/alice"


def test_update_only_lists_the_target_craft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Updating a revision scopes filesystem discovery to its Craft and revision."""
    original = bundle()
    store = seed(tmp_path, original)
    operations = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    current = operations.fetch(CraftUri(store, ID)).index
    paths = []
    entries = StoreFiles.entries

    def observed(self: StoreFiles, prefix: str = "") -> dict:
        paths.append(prefix)
        return entries(self, prefix)

    monkeypatch.setattr(StoreFiles, "entries", observed)
    assert operations.update is not None
    operations.update(CraftUri(store, ID), bundle("renamed", prior=original), current.digest)
    assert paths
    assert all(path.startswith(f"crafts/{ID}/") for path in paths)


@pytest.mark.parametrize("reselect", [False, True])
def test_update_reads_previous_metadata_and_verifies_reused_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, reselect: bool
) -> None:
    """New revisions need old metadata; selecting retained bytes still verifies every file."""
    original = bundle(payload=b"\xff\x00old payload")
    store = seed(tmp_path, original)
    operations = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    uri = CraftUri(store, ID)
    index = operations.fetch(uri).index
    if reselect:
        index = operations.update(uri, bundle("renamed", prior=original), index.digest).index
    prefix = f"crafts/{ID}/revisions/{selected(original)[7:]}/"
    paths = set()
    read = StoreFiles.read

    def observed(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        if path.startswith(prefix):
            paths.add(path)
        return read(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", observed)
    incoming = original if reselect else bundle("renamed", prior=original)
    result = operations.update(uri, incoming, index.digest)

    assert paths == {
        prefix + file.path for file in original.files if reselect or file.path in {"CRAFT.md", "craft_manifest.json"}
    }
    assert result.index.revisions[selected(original)] == index.revisions[selected(original)]
    pinned = CraftUri(store, ID, selected(original))
    for file in original.files:
        assert operations.fetch_file(pinned, file.path) == file


def test_large_stores_preserve_published_revisions(tmp_path: Path) -> None:
    """Growing past 10,000 entries cannot invalidate previously published bytes."""
    original = bundle()
    store = seed(tmp_path, original)
    for number in range(1000):
        install(tmp_path, bundle(f"craft-{number}", new_craft_id()))
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    operations = backend.operations
    previous = CraftUri(store, ID, selected(original))
    assert set(Client(backend, MemoryIndexState()).fetch(previous).revision.files.files) == set(original.files)
    assert operations.publish is not None
    new = bundle("another-craft", OTHER_ID)
    published = operations.publish(CraftUri(store, OTHER_ID), new)
    assert set(Client(backend, MemoryIndexState()).fetch(previous).revision.files.files) == set(original.files)
    assert set(
        Client(backend, MemoryIndexState()).fetch(CraftUri(store, OTHER_ID, published.revision)).revision.files.files
    ) == set(new.files)


@pytest.mark.parametrize("action", ["publish", "update", "deprecate", "revoke"])
@pytest.mark.parametrize(
    ("fault", "code"),
    [
        (errno.ENOENT, "InvalidStoredData"),
        (errno.EACCES, "PermissionDenied"),
        (errno.ELOOP, "InvalidStoredData"),
        (errno.EIO, "Unavailable"),
    ],
)
def test_precommit_read_failures_change_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, fault: int, code: str
) -> None:
    """Native read failures inside the adapter leave authoritative bytes unchanged and permit safe retry."""
    original = bundle()
    store = seed(tmp_path, original)
    operations = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    uri = CraftUri(store, ID)
    index = operations.fetch(uri).index
    native_open = os.open

    def broken(name: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if name == "craft_index.json":
            raise OSError(fault, "read failure")
        return native_open(name, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", broken)
    assert operations.publish is not None
    assert operations.update is not None
    assert operations.deprecate is not None
    assert operations.revoke is not None
    actions = {
        "publish": lambda: operations.publish(uri, original),
        "update": lambda: operations.update(uri, original, index.digest),
        "deprecate": lambda: operations.deprecate(uri, LifecycleChange("old"), index.digest),
        "revoke": lambda: operations.revoke(
            CraftUri(store, ID, selected(original)), LifecycleChange("unsafe"), index.digest
        ),
    }
    with pytest.raises(OperationError) as error:
        actions[action]()
    assert error.value.code == code
    assert error.value.retryable is (code == "Unavailable")
    assert (tmp_path / ".csp_store/crafts" / ID / "craft_index.json").read_bytes() == index.raw


def test_cold_client_can_replace_a_revoked_default(tmp_path: Path) -> None:
    """A conditional update can use a reviewed digest obtained by another client."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    uri = CraftUri(store, ID)
    initial = backend.operations.fetch(uri).index
    pinned = replace(uri, digest=initial.default_revision_digest)
    revoked = backend.operations.revoke(pinned, LifecycleChange("Unsafe"), initial.digest)

    client = Client(backend, MemoryIndexState())
    replacement = client.updater.update(uri, bundle("corrected", prior=original), revoked.index.digest)

    assert client.fetch(uri).for_use().digest == replacement.revision
    assert backend.operations.fetch(pinned).index.revisions[initial.default_revision_digest].revoked is not None


@pytest.mark.parametrize("prefix", ["csp+file://", "csp+file:", "csp+FILE://LOCALHOST"])
def test_publication_and_retained_history(tmp_path: Path, prefix: str) -> None:
    """Publish, rename, and reselect retained bytes without rewriting publication records."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    assert backend.operations.resolve is not None
    uri = CraftUri(StoreUri(prefix + str(store).removeprefix("csp+file://")), ID)
    first = bundle("file-retry")
    published = backend.operations.publish(uri, first)
    assert published.revision == selected(first)
    assert "name" not in published.index.document()
    assert set(Client(backend, MemoryIndexState()).fetch(uri).revision.files.files) == set(first.files)
    changed = bundle("bounded-retries", prior=first)
    updated = backend.operations.update(uri, changed, digest(published.index.raw))
    assert Client(backend, MemoryIndexState()).fetch(uri).revision.metadata.name == "bounded-retries"
    assert updated.index.updated_at > published.index.updated_at
    assert updated.index.revisions[published.revision] == published.index.revisions[published.revision]
    assert set(
        Client(backend, MemoryIndexState()).fetch(replace(uri, digest=published.revision)).revision.files.files
    ) == set(first.files)
    retained = backend.operations.update(uri, first, digest(updated.index.raw))
    assert Client(backend, MemoryIndexState()).fetch(uri).revision.metadata.name == "file-retry"
    assert retained.index.revisions == updated.index.revisions
    resolved = backend.operations.resolve(store)
    assert isinstance(resolved, ResolveResult)
    assert backend.operations.fetch(uri).index == retained.index
    assert not list((tmp_path / ".csp_store").glob(".stage-*"))


def test_conflicts_and_user_uri_binding(tmp_path: Path) -> None:
    """Reject changed resubmissions, stale indices, invalid pins, and unregistered actor claims."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    renamed = bundle("renamed", prior=bundle())
    actions = [
        (lambda: backend.operations.publish(uri, bundle(body="Changed.\n")), "AlreadyExists", None),
        (lambda: backend.operations.update(uri, renamed, STAMP), "PreconditionFailed", None),
        (
            lambda: backend.operations.publish(replace(uri, digest=initial.revision), bundle()),
            "InvalidParameter",
            None,
        ),
    ]
    for action, code, reason in actions:
        with pytest.raises(OperationError) as error:
            action()
        assert error.value.code == code
        assert error.value.reason == reason
        assert not error.value.retryable
        assert backend.operations.fetch(uri).index == initial.index
    with pytest.raises(OperationError) as error:
        backend.operations.update(uri, bundle("unrelated-history"), digest(initial.index.raw))
    assert error.value.code == "InvalidSubmission"
    assert backend.operations.fetch(uri).index == initial.index


@pytest.mark.parametrize("user_uri", [USER_URI, PUBLIC_USER_URI])
def test_backend_records_configured_write_identity(tmp_path: Path, user_uri: str) -> None:
    """The configured identity owns attribution across publication and lifecycle writes."""
    store = seed(tmp_path)
    factory = BackendFactory()
    backend = factory.file(roots=(tmp_path,), user_uri=user_uri)
    assert factory.file(roots=(tmp_path,), user_uri=user_uri) is backend
    assert backend.operations.publish is not None
    assert backend.operations.update is not None
    assert backend.operations.deprecate is not None
    assert backend.operations.revoke is not None
    uri = CraftUri(store, ID)
    first = bundle()
    published = backend.operations.publish(uri, first)
    assert published.index.revisions[published.revision].by == user_uri
    updated = backend.operations.update(uri, bundle("revised", prior=first), published.index.digest)
    assert updated.index.revisions[updated.revision].by == user_uri
    deprecated = backend.operations.deprecate(uri, LifecycleChange("Review"), updated.index.digest)
    assert deprecated.index.deprecated is not None
    assert deprecated.index.deprecated.by == user_uri
    pinned = replace(uri, digest=updated.revision)
    revoked = backend.operations.revoke(pinned, LifecycleChange("Withdraw"), deprecated.index.digest)
    assert revoked.index.revisions[updated.revision].revoked is not None
    assert revoked.index.revisions[updated.revision].revoked.by == user_uri


@pytest.mark.parametrize("prefix", ["csp+file://", "csp+file:", "csp+FILE://LOCALHOST"])
def test_lifecycle_and_revoked_reselection(tmp_path: Path, prefix: str) -> None:
    """Preserve revocation through reselection and enforce it in the verified client."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    assert backend.operations.deprecate is not None
    client = Client(backend, MemoryIndexState())
    uri = CraftUri(StoreUri(prefix + str(store).removeprefix("csp+file://")), ID)
    initial = backend.operations.publish(uri, bundle())
    state = LifecycleChange("Unsafe")
    revoked = backend.operations.revoke(replace(uri, digest=initial.revision), state, digest(initial.index.raw))
    selected_again = backend.operations.update(uri, bundle(), digest(revoked.index.raw))
    assert selected_again.index.revisions[initial.revision].revoked is not None
    assert selected_again.index.revisions[initial.revision].revoked.reason == state.reason
    with pytest.raises(RevokedError) as refused:
        client.fetch(uri)
    assert refused.value.details.default_revision_digest == initial.revision
    with pytest.raises(RevokedError):
        client.fetch(replace(uri, digest=initial.revision)).for_use()
    cleared = backend.operations.revoke(
        replace(uri, digest=initial.revision),
        LifecycleClear("Review complete"),
        digest(selected_again.index.raw),
    )
    client.fetch(uri).for_use()
    deprecated = backend.operations.deprecate(uri, LifecycleChange("Use another"), digest(cleared.index.raw))
    assert deprecated.index.deprecated is not None
    restored = backend.operations.deprecate(uri, LifecycleClear("Review complete"), digest(deprecated.index.raw))
    assert restored.index.deprecated is None
    with pytest.raises(OperationError):
        backend.operations.revoke(uri, state, digest(restored.index.raw))
    with pytest.raises(OperationError):
        backend.operations.deprecate(
            replace(uri, digest=initial.revision),
            LifecycleClear("Review complete"),
            digest(restored.index.raw),
        )
    with pytest.raises(OperationError):
        backend.operations.revoke(replace(uri, digest="sha256:" + "0" * 64), state, digest(restored.index.raw))
    with pytest.raises(OperationError):
        backend.operations.deprecate(uri, LifecycleChange("Wrong actor"), restored.index.updated_at)


def test_failure_before_index_keeps_previous_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Staging failures do not expose new publication or damage the old revision."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    original = transaction.write_file

    def fail(parent: int, file: File) -> None:
        if file.path == "CRAFT.md":
            raise OSError(errno.ENOSPC, "disk full")
        original(parent, file)

    monkeypatch.setattr(transaction, "write_file", fail)
    with pytest.raises(OperationError) as error:
        backend.operations.update(uri, bundle("new-name", prior=bundle()), digest(initial.index.raw))
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert error.value.backend == BackendDetail(namespace="file", reason="os_error", metadata={"errno": "ENOSPC"})
    assert backend.operations.fetch(uri).index == initial.index
    assert not list((tmp_path / ".csp_store").glob(".stage-*"))


@pytest.mark.parametrize(
    ("fault", "code"),
    [
        (errno.EROFS, "ReadOnly"),
        (errno.ELOOP, "InvalidStoredData"),
        (errno.ENOTDIR, "InvalidStoredData"),
        (errno.ESTALE, "Unavailable"),
    ],
)
def test_staging_failures_share_the_read_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: int, code: str
) -> None:
    """A read-only mount asks for another destination, and layout damage asks for repair, never a retry."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())

    def fail(_parent: int, _file: File) -> None:
        raise OSError(fault, "private")

    monkeypatch.setattr(transaction, "write_file", fail)
    with pytest.raises(OperationError) as error:
        backend.operations.update(uri, bundle("new-name", prior=bundle()), digest(initial.index.raw))
    assert (error.value.code, error.value.retryable) == (code, code == "Unavailable")
    assert error.value.backend == BackendDetail(
        namespace="file", reason="os_error", metadata={"errno": errno.errorcode[fault]}
    )
    assert backend.operations.fetch(uri).index == initial.index


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses directory permissions")
def test_read_only_store_denies_staging(tmp_path: Path) -> None:
    """A store the writer cannot modify asks for access instead of a retry, and changes nothing."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    store_dir = tmp_path / ".csp_store"
    mode = store_dir.stat().st_mode
    store_dir.chmod(0o550)
    try:
        with pytest.raises(OperationError) as error:
            backend.operations.update(uri, bundle("new-name", prior=bundle()), digest(initial.index.raw))
    finally:
        store_dir.chmod(mode)
    assert error.value.code == "PermissionDenied"
    assert error.value.action == ErrorAction.REQUEST_ACCESS
    assert not error.value.retryable
    assert error.value.backend == BackendDetail(namespace="file", reason="os_error", metadata={"errno": "EACCES"})
    assert backend.operations.fetch(uri).index == initial.index


def test_failed_unlock_keeps_the_operation_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Closing the store descriptor releases the lock, so an unlock failure never replaces a result or error."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    native = fcntl.flock

    def flock(fd: int, operation: int) -> None:
        if operation == fcntl.LOCK_UN:
            raise OSError(errno.EIO, "unlock failed")
        native(fd, operation)

    with monkeypatch.context() as patch:
        patch.setattr(filesystem.fcntl, "flock", flock)
        assert backend.operations.fetch(uri).index == initial.index
        with pytest.raises(OperationError) as error:
            backend.operations.fetch(CraftUri(store, OTHER_ID))
        assert error.value.code == "NotFound"
        with pytest.raises(OperationError) as error:
            backend.operations.update(uri, bundle("new-name", prior=bundle()), STAMP)
        assert error.value.code == "PreconditionFailed"
        updated = backend.operations.update(uri, bundle("new-name", prior=bundle()), initial.index.digest)
    assert backend.operations.fetch(uri).index == updated.index
    backend.operations.update(uri, bundle(), updated.index.digest)


def test_failed_close_keeps_the_read_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A descriptor close that reports failure after releasing the descriptor never replaces a read result."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,))
    native = os.close

    def close(fd: int) -> None:
        native(fd)
        raise OSError(errno.EIO, "close failed")

    monkeypatch.setattr(filesystem.os, "close", close)
    assert set(backend.operations.fetch(CraftUri(store, ID)).files.files) == {
        original.get("craft_manifest.json"),
        original.get("CRAFT.md"),
    }
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(CraftUri(store, OTHER_ID))
    assert error.value.code == "NotFound"


def test_failed_index_replacement_retains_verified_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry verifies retained unlisted bytes; it cannot adopt a damaged orphan revision."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    new = bundle("new-name", prior=bundle())

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "replacement failed")

    with monkeypatch.context() as patch:
        patch.setattr(transaction.os, "replace", fail)
        with pytest.raises(OperationError) as error:
            backend.operations.update(uri, new, digest(initial.index.raw))
        assert error.value.code == "Unavailable"
        assert error.value.retryable
        assert error.value.backend == BackendDetail(namespace="file", reason="os_error", metadata={"errno": "EIO"})
    assert backend.operations.fetch(uri).index == initial.index
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(replace(uri, digest=selected(new)))
    assert error.value.code == "NotFound"
    retained = tmp_path / ".csp_store/crafts" / ID / "revisions" / selected(new).removeprefix("sha256:")
    document = retained / "CRAFT.md"
    document.write_text("damaged")
    with pytest.raises(OperationError):
        backend.operations.update(uri, new, digest(initial.index.raw))
    document.write_bytes(new.get("CRAFT.md").content)
    updated = backend.operations.update(uri, new, digest(initial.index.raw))
    assert updated.revision == selected(new)


def test_unconfirmed_index_replacement_is_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure after index replacement is retryable, and resending the identical request changes nothing."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    new = bundle("new-name", prior=bundle())
    original = os.replace

    def fail(*args: object, **kwargs: object) -> None:
        original(*args, **kwargs)
        raise OSError(errno.EIO, "lost confirmation")

    with monkeypatch.context() as patch:
        patch.setattr(transaction.os, "replace", fail)
        with pytest.raises(OperationError) as error:
            backend.operations.update(uri, new, digest(initial.index.raw))
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert error.value.backend == BackendDetail(namespace="file", reason="os_error", metadata={"errno": "EIO"})
    committed = backend.operations.fetch(uri).index
    assert committed.default_revision_digest == selected(new)
    resent = backend.operations.update(uri, new, digest(initial.index.raw))
    assert (resent.revision, resent.index) == (selected(new), committed)
    assert backend.operations.fetch(uri).index == committed


def _publish(root: str, identity: str) -> str:
    """Race independent processes against the same filesystem namespace."""
    path = Path(root)
    backend = BackendFactory().file(roots=(path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    try:
        backend.operations.publish(CraftUri(StoreUri("csp+" + path.as_uri()), identity), bundle(identity=identity))
    except OperationError as exc:
        return f"{exc.code}:{exc.reason}"
    return "published"


def test_cross_process_duplicate_names(tmp_path: Path) -> None:
    """Distinct IDs with the same name both publish and paginate in ID order."""
    store = seed(tmp_path)
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn")) as pool:
        results = list(pool.map(_publish, [str(tmp_path)] * 2, [ID, OTHER_ID]))
    assert results == ["published", "published"]

    operations = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    first = operations.list_crafts(CraftListRequest(store, limit=1))
    second = operations.list_crafts(CraftListRequest(store, limit=1, cursor=first.next_cursor))
    entries = [first.crafts[0], second.crafts[0]]
    assert [entry.name for entry in entries] == ["retry-helper", "retry-helper"]
    assert [entry.uri.id for entry in entries] == sorted([ID, OTHER_ID])
    assert second.next_cursor is None


def test_stdio_publication(tmp_path: Path) -> None:
    """Perform a complete mutation and verified fetch over the real stdio binding."""
    store = seed(tmp_path)
    registration = StdioRegistration(
        addressing=StoreAddressing(store),
        command=(
            sys.executable,
            "-m",
            "csp_backend_file",
            "serve",
            "--stdio",
            "--root",
            str(tmp_path),
            "--user-uri",
            PUBLIC_USER_URI,
        ),
    )
    with connect_stdio({"file": registration}, MemoryIndexState()) as client:
        assert client.publisher is not None
        published = client.publisher.publish(CraftUri(store, ID), bundle())
        assert published.index.revisions[published.revision].by == PUBLIC_USER_URI
        assert client.fetch(CraftUri(store, ID)).for_use().digest == selected(bundle())


def test_source_history(tmp_path: Path) -> None:
    """Check available source history before recording a cross-store publication."""
    source_root, target_root = tmp_path / "source", tmp_path / "target"
    source_store = seed(source_root, bundle())
    target_store = seed(target_root)
    backend = BackendFactory().file(roots=(source_root, target_root), user_uri=USER_URI)
    assert backend.operations.publish is not None
    backend.operations.publish(CraftUri(target_store, OTHER_ID), bundle(identity=OTHER_ID))
    source = CraftUri(source_store, ID, selected(bundle()))
    destination = CraftUri(target_store, ID)
    with pytest.raises(OperationError):
        backend.operations.publish(destination, bundle("unrelated"), source)
    published = backend.operations.publish(destination, bundle(), source)
    assert published.revision == source.digest
    assert published.index.revisions[published.revision].source == source
    client = Client(backend, MemoryIndexState())
    assert client.fetch(destination).for_use().digest == published.revision


def test_rename_selects_new_revision_and_preserves_uri(tmp_path: Path) -> None:
    """Changing the Craft name writes a new revision and index."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    operations = backend.operations
    uri = CraftUri(store, ID)
    first = bundle()
    initial = operations.publish(uri, first)
    index_path = tmp_path / ".csp_store" / "crafts" / ID / "craft_index.json"
    read = operations.fetch(uri)
    renamed = operations.update(uri, bundle("new-name", prior=first), read.index.digest)

    client = Client(backend, MemoryIndexState())
    assert client.fetch(replace(uri, digest=initial.revision)).revision.metadata.name == "retry-helper"
    assert client.fetch(uri).revision.metadata.name == "new-name"
    assert renamed.revision != initial.revision
    assert index_path.read_bytes() == renamed.index.raw


def test_missing_retained_revision_cannot_be_reconstructed(tmp_path: Path) -> None:
    """Reject a rollback to a listed revision whose files are missing."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = backend.operations.publish(uri, bundle())
    new = backend.operations.update(uri, bundle("new-name", prior=bundle()), digest(initial.index.raw))
    root = tmp_path / ".csp_store/crafts" / ID / "revisions" / initial.revision.removeprefix("sha256:")
    root.rename(root.with_name("missing-revision"))
    with raises_cause("missing"):
        backend.operations.update(uri, bundle(), digest(new.index.raw))


@pytest.mark.parametrize(
    "change",
    [
        {"id": OTHER_ID},
        {
            "evidence": [
                {
                    "kind": "agent_session",
                    "summary": "Local session evidence",
                    "at": STAMP,
                    "by": USER_URI,
                    "references": [{"type": "url", "value": "csp+file:///private/session.jsonl"}],
                }
            ]
        },
    ],
)
def test_invalid_publication_leaves_empty_store(tmp_path: Path, change: dict) -> None:
    """Reject identity mismatch and local-only evidence before creating a published index."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.publish is not None
    with pytest.raises(OperationError) as error:
        backend.operations.publish(CraftUri(store, ID), metadata_change(bundle(), change))
    assert isinstance(error.value, OperationError)
    assert not error.value.retryable
    if "evidence" in change:
        assert error.value.code == "InvalidSubmission"
        assert error.value.reason == "audience_mismatch"
    assert not (tmp_path / ".csp_store/crafts").exists()


def test_reader_waits_for_atomic_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second backend sees the committed state after an in-progress writer releases its lock."""
    store = seed(tmp_path)
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    reader = BackendFactory().file(roots=(tmp_path,))
    assert writer.operations.publish is not None
    uri = CraftUri(store, ID)
    initial = writer.operations.publish(uri, bundle())
    ready, release = Event(), Event()
    original = transaction.os.replace

    def pause(*args: object, **kwargs: object) -> None:
        ready.set()
        assert release.wait(10)
        original(*args, **kwargs)

    monkeypatch.setattr(transaction.os, "replace", pause)
    new = bundle("new-name", prior=bundle())
    with ThreadPoolExecutor(max_workers=2) as pool:
        writing = pool.submit(writer.operations.update, uri, new, digest(initial.index.raw))
        assert ready.wait(10)
        reading = pool.submit(reader.operations.fetch, uri)
        try:
            with pytest.raises(TimeoutError):
                reading.result(timeout=0.05)
        finally:
            release.set()
        assert writing.result(timeout=10).revision == selected(new)
        assert reading.result(timeout=10).index.default_revision_digest == selected(new)
