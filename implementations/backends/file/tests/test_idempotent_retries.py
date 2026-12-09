"""Resending an applied mutation succeeds with the current state and leaves every stored byte unchanged."""

import json
import shutil
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from csp_sdk.backend import Backend, BackendOperations, DeletionChange, LifecycleChange, StoreAddressing, StoreAudience
from csp_sdk.client import Client, MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.client.testing import check_craft_replays
from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.toolbox.file_store import revision_root
from helpers import ID, USER_URI, bundle, metadata_change, seed, selected

from csp_backend_file import transaction
from csp_backend_file.factory import BackendFactory

OTHER_USER_URI = "github.com/alice"
PERSONAL = StoreAudience(scope="personal")


def _files(root: Path) -> dict[Path, tuple[bytes | None, int, int, int]]:
    """Record store contents, permissions and file identities to catch identical rewrites."""
    result = {}
    for path in (root / ".csp_store").rglob("*"):
        stat = path.stat()
        result[path.relative_to(root)] = (
            path.read_bytes() if path.is_file() else None,
            stat.st_mode,
            stat.st_ino,
            stat.st_mtime_ns,
        )
    return result


def _backend(root: Path, actor: str = USER_URI) -> Backend:
    return BackendFactory().file(roots=(root,), user_uri=actor)


def _store_metadata(store: StoreUri, name: str = "draft") -> bytes:
    return json.dumps(
        {
            "csp_spec": "0.19.0",
            "uri": str(store),
            "name": name,
            "description": "Test store",
            "guidelines": "Reviewed content",
            "tags": [],
            "curator": {"uri": USER_URI},
        }
    ).encode()


def _rejected(call: Callable[[], object], code: str) -> None:
    with pytest.raises(OperationError) as error:
        call()
    assert (error.value.code, error.value.retryable) == (code, False)


def test_publish_retry_rejects_changed_content_or_author(tmp_path: Path) -> None:
    """Changing bytes or switching configured actors cannot claim a published ID."""
    store = seed(tmp_path)
    publish = _backend(tmp_path).operations.publish
    uri = CraftUri(store, ID)
    publish(uri, bundle())
    before = _files(tmp_path)

    _rejected(lambda: publish(uri, bundle(body="Changed.\n")), "AlreadyExists")
    _rejected(lambda: _backend(tmp_path, OTHER_USER_URI).operations.publish(uri, bundle()), "AlreadyExists")
    assert _files(tmp_path) == before


@pytest.mark.parametrize("operation", ["publish", "update"])
@pytest.mark.parametrize("fault", ["retained_file", "audience"])
def test_publication_retry_validates_current_destination(tmp_path: Path, operation: str, fault: str) -> None:
    """A matching index cannot acknowledge damaged content or a now-incompatible audience."""
    root = tmp_path / "store"
    store = seed(root)
    root.chmod(0o700)
    operations = _backend(tmp_path).operations
    uri = CraftUri(store, ID)
    submitted = bundle() if operation == "publish" else bundle("renamed", prior=bundle())
    files = metadata_change(
        submitted, {"evidence": [{"summary": "Observed", "allowed_audience": {"scope": "personal"}}]}
    )
    if operation == "publish":
        send = partial(operations.publish, uri, files)
    else:
        initial = operations.publish(uri, bundle())
        send = partial(operations.update, uri, files, initial.index.digest)
    result = send()

    if fault == "retained_file":
        (root / revision_root(ID, result.revision) / "references/notes.md").write_bytes(b"Altered notes.\n")
    else:
        tmp_path.chmod(0o750)
        root.chmod(0o750)
        (root / ".csp_store").chmod(0o750)
    before = _files(root)

    with pytest.raises(OperationError) as error:
        send()

    assert error.value.code == ("InvalidStoredData" if fault == "retained_file" else "InvalidSubmission")
    if fault == "audience":
        assert error.value.reason == "audience_mismatch"
    assert not error.value.retryable
    assert _files(root) == before


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
def test_lifecycle_retry_rejects_another_author(tmp_path: Path, operation: str) -> None:
    """Another configured actor cannot replay a recorded lifecycle decision."""
    store = seed(tmp_path, bundle())
    operations = _backend(tmp_path).operations
    change = operations.deprecate if operation == "deprecate" else operations.revoke
    uri = CraftUri(store, ID, None if operation == "deprecate" else selected(bundle()))
    reviewed = operations.fetch(CraftUri(store, ID)).index.digest
    change(uri, LifecycleChange("Unsafe"), reviewed)
    before = _files(tmp_path)

    other = _backend(tmp_path, OTHER_USER_URI).operations
    other_change = other.deprecate if operation == "deprecate" else other.revoke
    _rejected(lambda: other_change(uri, LifecycleChange("Unsafe"), reviewed), "PreconditionFailed")
    assert _files(tmp_path) == before


@pytest.mark.parametrize("target", ["craft", "revision"])
def test_deletion_retry_requires_configured_actor(tmp_path: Path, target: str) -> None:
    """A read-only registration cannot retry a completed deletion."""
    store = seed(tmp_path, bundle())
    operations = _backend(tmp_path).operations
    uri = CraftUri(store, ID)
    reviewed = operations.fetch(uri).index.digest
    delete = operations.delete
    if target == "revision":
        reviewed = operations.update(uri, bundle("renamed", prior=bundle()), reviewed).index.digest
        uri = CraftUri(store, ID, selected(bundle()))
        delete = operations.delete_revision
    delete(uri, DeletionChange(), reviewed)
    before = _files(tmp_path)

    readonly = BackendFactory().file(roots=(tmp_path,)).operations
    assert readonly.delete is None
    assert readonly.delete_revision is None
    assert _files(tmp_path) == before


@pytest.mark.parametrize("target", ["craft", "revision"])
def test_deletion_retry_removes_files_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    """A retry finishes cleanup without changing the committed deletion."""
    store = seed(tmp_path, bundle())
    operations = _backend(tmp_path).operations
    assert operations.update is not None
    assert operations.delete is not None
    assert operations.delete_revision is not None
    uri = CraftUri(store, ID)
    reviewed = operations.update(uri, bundle("renamed", prior=bundle()), operations.fetch(uri).index.digest)
    old = CraftUri(store, ID, selected(bundle()))
    original = shutil.rmtree

    def failing(path: str, *args: object, **kwargs: object) -> None:
        if path == "revisions" or path.startswith("revisions/"):
            raise PermissionError("busy")
        original(path, *args, **kwargs)

    def delete() -> bytes:
        if target == "craft":
            return operations.delete(uri, DeletionChange(), reviewed.index.digest).index.raw
        return operations.delete_revision(old, DeletionChange(), reviewed.index.digest).index.raw

    with monkeypatch.context() as patch:
        patch.setattr(transaction.shutil, "rmtree", failing)
        with pytest.raises(UnavailableError, match="revision file cleanup failed"):
            delete()
    craft = tmp_path / ".csp_store" / "crafts" / ID
    index = (craft / "craft_index.json").read_bytes()
    doomed = craft / "revisions"
    if target == "revision":
        doomed /= selected(bundle()).removeprefix("sha256:")
    assert doomed.is_dir()
    assert delete() == index
    assert not doomed.exists()


@pytest.mark.parametrize("transport", ["operations", "client", "stdio"])
def test_mutation_replays(tmp_path: Path, transport: str) -> None:
    """Run the same replay contract directly and through both verified client transports."""
    root = tmp_path / "store"
    store = StoreUri("csp+" + root.resolve().as_uri())

    def check(target: BackendOperations | Client) -> None:
        create = target.create_store if isinstance(target, BackendOperations) else target.store_creator.create
        metadata = _store_metadata(store)
        created = create(store, metadata, PERSONAL)
        before = _files(root)
        assert create(store, metadata, PERSONAL) == created
        assert _files(root) == before
        _rejected(lambda: create(store, _store_metadata(store, "other"), PERSONAL), "AlreadyExists")
        assert _files(root) == before
        first = bundle()
        current = bundle("renamed", prior=first)
        check_craft_replays(target, CraftUri(store, ID), first, current, USER_URI, lambda: _files(root))

    if transport != "stdio":
        backend = _backend(tmp_path)
        check(backend.operations if transport == "operations" else Client(backend, MemoryIndexState()))
        return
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
            USER_URI,
        ),
    )
    with connect_stdio({"file": registration}, MemoryIndexState()) as client:
        check(client)
