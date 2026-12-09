"""Store creation: complete or absent, never merged, private, bounded by the roots, and ready to publish into."""

import errno
import json
import multiprocessing
import stat
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest
from csp_sdk.backend import BackendOperations, StoreAddressing, StoreAudience
from csp_sdk.backend.contracts import StoreCreateResult
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.errors import (
    AlreadyExistsError,
    InvalidParameterError,
    InvalidSubmissionError,
    OperationError,
    ReadOnlyError,
    UnavailableError,
)
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.store import store_metadata_digest, validate_store
from csp_sdk.rpc.dispatch import INVALID_PARAMS, Dispatcher, RpcError
from csp_sdk.testing import check_rpc_reads
from helpers import ID, OTHER_ID, USER_URI, bundle

from csp_backend_file import provisioning
from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import StoreFiles
from csp_backend_file.provisioning import README


def _metadata(store: StoreUri, name: str = "draft") -> bytes:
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


def _store(path: Path) -> StoreUri:
    return StoreUri("csp+" + path.resolve().as_uri())


def _operations(root: Path) -> BackendOperations:
    return BackendFactory().file(roots=(root,), user_uri=USER_URI).operations


def _create(
    operations: BackendOperations, store: StoreUri, metadata: bytes, scope: str = "personal"
) -> StoreCreateResult:
    assert operations.create_store is not None
    return operations.create_store(
        store,
        metadata,
        StoreAudience(scope=scope),
    )


def _create_rpc(root: Path, store: StoreUri, scope: str) -> None:
    backend = BackendFactory().file(roots=(root,), user_uri=USER_URI)
    metadata = json.loads(_metadata(store))
    del metadata["csp_spec"], metadata["uri"]
    Dispatcher(backend).call(
        "stores/create",
        {"store_uri": str(store), "metadata": metadata, "audience": {"scope": scope}},
    )


def _create_in_process(root: str, name: str) -> str:
    """Run in a separate process, reporting only a picklable result."""
    store = _store(Path(root) / "store")
    try:
        _create(_operations(Path(root)), store, _metadata(store, name))
    except AlreadyExistsError:
        return "exists"
    return "created"


def test_created_store_is_private_complete_and_acknowledged(tmp_path: Path) -> None:
    """The store holds the submitted bytes and the spec README, denies other users, and resolves as private."""
    store = _store(tmp_path / "store")
    metadata = _metadata(store)
    operations = _operations(tmp_path)

    result = _create(operations, store, metadata)

    directory = tmp_path / "store" / ".csp_store"
    assert (directory / "csp_store.json").read_bytes() == metadata
    assert (directory / "README.md").read_text(encoding="utf-8") == README
    assert stat.S_IMODE(directory.stat().st_mode) & 0o007 == 0
    assert result.store_uri == store
    assert result.store_metadata_digest == store_metadata_digest(metadata)
    assert result.store_audience.scope == "personal"
    resolved = operations.resolve(store)
    assert (resolved.store_metadata, resolved.store_audience.scope) == (metadata, "personal")


def test_created_store_accepts_a_publication(tmp_path: Path) -> None:
    """A created store is ready for the first publication with no further setup."""
    store = _store(tmp_path)
    operations = _operations(tmp_path)
    _create(operations, store, _metadata(store))

    assert operations.publish is not None
    operations.publish(CraftUri(store, ID), bundle())

    assert operations.fetch(CraftUri(store, ID)).index.id == ID


def test_client_creates_over_stdio(tmp_path: Path) -> None:
    """The verified Client creates and resolves a store through the real backend process."""
    store = _store(tmp_path / "store")
    metadata = _metadata(store)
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
        assert client.store_creator is not None
        assert client.store_resolver is not None
        created = client.store_creator.create(store, metadata, StoreAudience(scope="personal"))
        retried = client.store_creator.create(store, metadata, StoreAudience(scope="personal"))
        resolved = client.store_resolver.resolve(store)
    assert created.browser_url == retried.browser_url == resolved.browser_url
    assert created.browser_url == (tmp_path / "store/.csp_store/csp_store.json").as_uri()
    # RPC carries metadata as canonical JSON values, so compare the digest rather than the submitted bytes.
    assert store_metadata_digest(resolved.store_metadata) == store_metadata_digest(metadata)
    assert resolved.store_audience.scope == "personal"


def test_creation_requires_a_writer_registration(tmp_path: Path) -> None:
    """A read-only registration offers no creation, and discovery matches the supplied operations."""
    store = _store(tmp_path)
    _create(_operations(tmp_path), store, _metadata(store))
    _operations(tmp_path).publish(CraftUri(store, ID), bundle())
    read_only = BackendFactory().file(roots=(tmp_path,))
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)

    assert read_only.operations.create_store is None
    assert writer.operations.create_store is not None
    check_rpc_reads(read_only, CraftUri(store, ID), CraftUri(store, OTHER_ID))
    check_rpc_reads(writer, CraftUri(store, ID), CraftUri(store, OTHER_ID))


def test_existing_store_is_not_merged_or_replaced(tmp_path: Path) -> None:
    """A second creation fails without touching the first store or leaving staging files."""
    store = _store(tmp_path)
    metadata = _metadata(store)
    operations = _operations(tmp_path)
    _create(operations, store, metadata)

    with pytest.raises(AlreadyExistsError) as raised:
        _create(operations, store, _metadata(store, name="other"))

    assert not raised.value.retryable
    assert (tmp_path / ".csp_store" / "csp_store.json").read_bytes() == metadata
    assert [p.name for p in tmp_path.iterdir()] == [".csp_store"]


@pytest.mark.parametrize("scope", ["shared", "organization", "public"])
def test_unenforceable_scope_is_rejected_before_any_write(tmp_path: Path, scope: str) -> None:
    """Only OS permissions control access, so wider audience scopes are refused."""
    store = _store(tmp_path / "store")

    with pytest.raises(RpcError) as raised:
        _create_rpc(tmp_path, store, scope)

    assert raised.value.code == INVALID_PARAMS
    assert raised.value.data == {
        "reason": "invalid_value",
        "parameter": "/audience",
        "backend": {"namespace": "file", "reason": "creation_requires_personal_scope"},
    }
    assert list(tmp_path.iterdir()) == []


def test_metadata_for_another_store_is_rejected_before_any_write(tmp_path: Path) -> None:
    """Metadata naming a different URI fails validation before the filesystem is touched."""
    store = _store(tmp_path / "store")

    with pytest.raises(InvalidSubmissionError) as raised:
        _create(_operations(tmp_path), store, _metadata(_store(tmp_path / "elsewhere")))

    assert not raised.value.retryable
    assert list(tmp_path.iterdir()) == []


def test_store_outside_the_trusted_roots_is_rejected(tmp_path: Path) -> None:
    """Creation honors the same directory boundaries as every other operation."""
    trusted, outside = tmp_path / "trusted", tmp_path / "outside"
    trusted.mkdir()
    outside.mkdir()
    store = _store(outside)

    with pytest.raises(InvalidParameterError) as raised:
        _create(_operations(trusted), store, _metadata(store))

    assert not raised.value.retryable
    assert list(outside.iterdir()) == []


def test_missing_parent_is_never_created(tmp_path: Path) -> None:
    """Only the final store directory is created."""
    store = _store(tmp_path / "missing" / "store")

    with pytest.raises(OperationError) as raised:
        _create(_operations(tmp_path), store, _metadata(store))

    assert not raised.value.retryable
    assert list(tmp_path.iterdir()) == []


def test_failure_before_install_leaves_no_store_or_staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed write leaves nothing behind, and a full disk is worth retrying later."""

    def fail(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "injected")

    monkeypatch.setattr(provisioning, "write_file", fail)
    store = _store(tmp_path)

    with pytest.raises(OperationError) as raised:
        _create(_operations(tmp_path), store, _metadata(store))

    assert (raised.value.code, raised.value.retryable) == ("Unavailable", True)
    assert list(tmp_path.iterdir()) == []


def test_a_read_only_filesystem_is_reported_as_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Creation classifies a read-only filesystem as publication does, so clients get the right recovery."""

    def fail(*_args: object) -> None:
        raise OSError(errno.EROFS, "injected")

    monkeypatch.setattr(provisioning, "write_file", fail)
    store = _store(tmp_path)

    with pytest.raises(ReadOnlyError) as raised:
        _create(_operations(tmp_path), store, _metadata(store))

    assert not raised.value.retryable
    assert list(tmp_path.iterdir()) == []


def test_failure_after_install_is_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once the store is visible, a later failure is retryable, and the identical retry succeeds unchanged."""
    original = provisioning.os.fsync
    root = tmp_path / "store"
    attempted = []

    def fsync_root(fd: int) -> None:
        if (root / ".csp_store").is_dir():
            attempted.append(provisioning.os.fstat(fd).st_ino)
            raise OSError(errno.EIO, "injected")
        original(fd)

    store = _store(root)
    metadata = _metadata(store)
    with monkeypatch.context() as patch:
        patch.setattr(provisioning.os, "fsync", fsync_root)
        with pytest.raises(UnavailableError) as raised:
            _create(_operations(tmp_path), store, metadata)
        with pytest.raises(UnavailableError) as retry:
            _create(_operations(tmp_path), store, metadata)

    assert raised.value.retryable
    assert retry.value.retryable
    assert attempted == [root.stat().st_ino, root.stat().st_ino]
    assert (root / ".csp_store" / "csp_store.json").read_bytes() == metadata
    result = _create(_operations(tmp_path), store, metadata)
    assert result.store_metadata_digest == store_metadata_digest(metadata)
    assert (root / ".csp_store" / "csp_store.json").read_bytes() == metadata


def test_existing_store_read_failure_is_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A temporary read failure cannot establish a conflict with the existing store."""
    store = _store(tmp_path)
    metadata = _metadata(store)
    operations = _operations(tmp_path)
    _create(operations, store, metadata)
    failure = UnavailableError("store metadata temporarily unavailable")

    def read(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(StoreFiles, "read", read)
    with pytest.raises(UnavailableError) as error:
        _create(operations, store, metadata)

    assert error.value is failure
    assert error.value.retryable


def test_concurrent_creators_produce_one_complete_store(tmp_path: Path) -> None:
    """Exactly one of several different stores wins. Every loser is told the store exists and sees no partial one."""
    names = [f"draft-{number}" for number in range(8)]
    with ProcessPoolExecutor(max_workers=8, mp_context=multiprocessing.get_context("spawn")) as pool:
        results = list(pool.map(_create_in_process, [str(tmp_path)] * 8, names))

    assert sorted(results) == ["created"] + ["exists"] * 7
    assert [p.name for p in (tmp_path / "store").iterdir()] == [".csp_store"]
    store = _store(tmp_path / "store")
    validate_store((tmp_path / "store" / ".csp_store" / "csp_store.json").read_bytes(), store)


def test_personal_creation_refuses_unverified_acl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A requested owner-only store cannot inherit uninspected grants."""
    monkeypatch.setattr(provisioning, "has_acl", lambda _fd: True)
    store = _store(tmp_path / "store")
    with pytest.raises(RpcError) as error:
        _create_rpc(tmp_path, store, "personal")
    assert error.value.code == INVALID_PARAMS
    assert error.value.data == {
        "reason": "invalid_value",
        "parameter": "/audience",
        "backend": {"namespace": "file", "reason": "personal_requires_no_extra_acl_grants"},
    }
    assert not (tmp_path / "store" / ".csp_store").exists()
