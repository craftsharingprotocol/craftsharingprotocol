"""Filesystem verification, isolation, canonical identity, and conditional resolution."""

import errno
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_sdk.backend import ResolveResult, SearchRequest
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import BackendDetail, OperationError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.testing import check_reads, check_rpc_reads
from helpers import ID, OTHER_ID, USER_URI, bundle, install, raises_cause, seed, selected

from csp_backend_file import filesystem
from csp_backend_file.addressing import FileAddressing
from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import FileStores, StoreFiles
from csp_backend_file.reading import reader

INVALID_STORED_DATA = 1008


@pytest.mark.parametrize("failure", [FileNotFoundError, PermissionError])
def test_unreadable_store_has_same_error_as_missing_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: type[OSError]
) -> None:
    """The initial directory lookup exposes no access or existence distinction."""
    stores = FileStores((tmp_path,))
    monkeypatch.setattr(filesystem, "directory", Mock(side_effect=failure("private path")))
    with pytest.raises(OperationError) as error, stores.open(StoreUri("csp+" + tmp_path.as_uri())):
        pytest.fail("store opened")
    assert error.value.code == "NotFound"
    assert error.value.message == "store is unavailable"
    assert error.value.public_data() == {"resource": {"kind": "store"}}


def test_fetch_and_resolve(tmp_path: Path) -> None:
    """Fetch original bytes and executable states through the verified SDK client."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,))
    client = Client(backend, MemoryIndexState())
    for pin in (None, selected(original)):
        result = client.fetch(CraftUri(store, ID, pin)).for_use()
        assert set(result.files.files) == set(original.files)
    assert backend.operations.resolve is not None
    resolved = backend.operations.resolve(store)
    assert isinstance(resolved, ResolveResult)
    assert resolved.store_audience.scope == "personal"
    assert backend.operations.publish is None
    assert backend.operations.deprecate is None
    assert backend.operations.search is not None
    check_reads(backend, CraftUri(store, ID), CraftUri(store, OTHER_ID))
    check_rpc_reads(backend, CraftUri(store, ID), CraftUri(store, OTHER_ID))


@pytest.mark.parametrize("prefix", ["csp+file://", "csp+file:", "csp+file://LOCALHOST"])
def test_local_uri_aliases_share_registered_identity(tmp_path: Path, prefix: str) -> None:
    """Resolve supported spellings to canonical metadata, catalog entries, and verified bytes."""
    root = tmp_path / "Team crafts:é%2F"
    original = bundle()
    store = seed(root, original)
    path = str(store).removeprefix("csp+file://").replace("Team", "%54eam").replace("%3A", "%3a")
    requested = StoreUri(prefix + path)
    backend = BackendFactory().file(roots=(root,))
    result = Client(backend, MemoryIndexState()).fetch(CraftUri(requested, ID)).for_use()
    assert set(result.files.files) == set(original.files)
    assert backend.operations.resolve is not None
    resolved = backend.operations.resolve(requested)
    assert isinstance(resolved, ResolveResult)
    assert json.loads(resolved.store_metadata)["uri"] == str(store)


@pytest.mark.parametrize(
    "address",
    [
        "csp+file://server.example/srv/crafts",
        "csp+file://[::1]/srv/crafts",
        "csp+file:///srv/a%2fb",
        "csp+file:///srv/a%00b",
    ],
)
def test_unsupported_locations_never_open_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """Reject unsupported authorities and path bytes before any filesystem access."""
    stores = FileStores((tmp_path,))
    opened = Mock(side_effect=AssertionError("unexpected filesystem access"))
    monkeypatch.setattr(filesystem, "directory", opened)
    with pytest.raises((CspError, OperationError)) as error, stores.open(StoreUri(address)):
        pytest.fail("unsupported location opened")
    if isinstance(error.value, OperationError):
        assert error.value.code == "InvalidParameter"
        assert error.value.reason == "invalid_store_uri"
        assert error.value.details.resource.kind == "store"
    opened.assert_not_called()


def test_empty_store_and_missing_craft(tmp_path: Path) -> None:
    """A store with no crafts directory resolves but cannot supply a Craft."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.resolve is not None
    result = backend.operations.resolve(store)
    assert isinstance(result, ResolveResult)
    assert json.loads(result.store_metadata)["uri"] == str(store)
    with pytest.raises(OperationError, match="not published") as error:
        backend.operations.fetch(CraftUri(store, ID))
    assert error.value.code == "NotFound"


@pytest.mark.parametrize("fault", ["tamper", "extra", "empty-dir", "missing", "symlink", "hardlink", "fifo", "execute"])
def test_corrupt_revision(tmp_path: Path, fault: str) -> None:
    """Publication rejects incomplete or unsafe retained revisions."""
    original = bundle()
    store = seed(tmp_path)
    revision = install(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    uri = CraftUri(store, ID)
    index = backend.operations.fetch(uri).index
    index = backend.operations.update(uri, bundle("renamed", prior=original), index.digest).index
    target = revision / "references/notes.md"
    if fault == "tamper":
        target.write_bytes(b"tampered")
    elif fault == "extra":
        (revision / "extra.txt").write_text("extra")
    elif fault == "empty-dir":
        (revision / "empty").mkdir()
    elif fault == "execute":
        target.chmod(0o750)
    else:
        target.unlink()
        if fault == "symlink":
            target.symlink_to(revision / "CRAFT.md")
        elif fault == "hardlink":
            target.hardlink_to(revision / "CRAFT.md")
        elif fault == "fifo":
            os.mkfifo(target)
    with pytest.raises(OperationError) as error:
        backend.operations.update(uri, original, index.digest)
    assert error.value.code == "InvalidStoredData"


@pytest.mark.parametrize("fault", ["missing", "corrupt"])
def test_fetch_defers_attachment_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    """The content projection inventories attachments and verifies their bytes only on request."""
    original = bundle()
    store = seed(tmp_path, original)
    revision = tmp_path / ".csp_store/crafts" / ID / "revisions" / selected(original)[7:]
    attachment = revision / "references/notes.md"
    if fault == "missing":
        attachment.unlink()
    else:
        attachment.write_bytes(b"corrupt")
    backend = BackendFactory().file(roots=(tmp_path,))
    reads = []
    read = StoreFiles.read

    def observed(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        reads.append(path)
        return read(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", observed)
    dispatcher = Dispatcher(backend)
    result = dispatcher.call("crafts/fetch", {"craft_uri": str(CraftUri(store, ID))})
    assert result["craft"]["revision"]["content"]["text"] == "# retry-helper\n\nUse a bound.\n"
    assert result["craft"]["revision"]["manifest"]["csp_spec"] == "0.19.0"
    assert set(result["craft"]["revision"]["manifest"]["assets"]) == {"references/notes.md", "scripts/run.sh"}
    assert all(not path.endswith(("notes.md", "run.sh")) for path in reads)
    with pytest.raises(RpcError) as error:
        dispatcher.call(
            "crafts/assets/fetch",
            {"craft_uri": str(CraftUri(store, ID, selected(original))), "path": "references/notes.md"},
        )
    assert error.value.code == INVALID_STORED_DATA


def test_index_and_identity_fail_closed(tmp_path: Path) -> None:
    """Canonical metadata, authoritative indices, and requested digests must agree."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,))
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(CraftUri(store, ID, "sha256:" + "0" * 64))
    assert error.value.code == "NotFound"
    index = tmp_path / ".csp_store/crafts" / ID / "craft_index.json"
    index.unlink()
    with raises_cause("authoritative index"):
        backend.operations.fetch(CraftUri(store, ID))
    install(tmp_path, original)
    meta = tmp_path / ".csp_store/csp_store.json"
    data = json.loads(meta.read_bytes())
    data["uri"] = "csp+file:///different/store"
    meta.write_text(json.dumps(data))
    with raises_cause("identity"):
        backend.operations.fetch(CraftUri(store, ID))


def test_store_reads_distinct_ids_with_the_same_name(tmp_path: Path) -> None:
    """Index reads group publications by Craft ID."""
    store = seed(tmp_path, bundle())
    install(tmp_path, bundle(identity=OTHER_ID))
    with FileStores((tmp_path,)).open(store) as files:
        assert set(reader(files, store).indices()) == {ID, OTHER_ID}


def test_scope_and_symlink_replacement(tmp_path: Path) -> None:
    """Explicit registrations reject other stores, alternate spellings, and replaced roots."""
    path = tmp_path / "team store"
    store = seed(path, bundle())
    backend = BackendFactory().file(roots=(path,))
    for other, code in (
        (StoreUri("csp+file:///not-registered/store"), "InvalidParameter"),
        (StoreUri(str(store).replace("%20", "%2520")), "InvalidParameter"),
    ):
        with pytest.raises(OperationError) as error:
            backend.operations.fetch(CraftUri(other, ID))
        assert error.value.code == code
    for suffix in ("/.", "/../team%20store", "//"):
        with pytest.raises(CspError):
            backend.operations.fetch(CraftUri(StoreUri(str(store) + suffix), ID))
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(CraftUri(StoreUri("csp+https://github.com/a/b"), ID))
    assert error.value.code == "InvalidParameter"
    assert error.value.reason == "backend_scope_mismatch"
    assert error.value.details.resource.kind == "store"
    moved = tmp_path / "moved"
    path.rename(moved)
    path.symlink_to(moved, target_is_directory=True)
    with pytest.raises(OperationError):
        backend.operations.fetch(CraftUri(store, ID))


def test_resolution_checks_current_access_and_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Conditional reads revalidate access and metadata without fetching content payloads."""
    store = seed(tmp_path, bundle())
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.resolve is not None
    original = StoreFiles.read

    def read(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        assert not path.startswith("crafts/")
        return original(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", read)
    backend.operations.resolve(store)
    (tmp_path / ".csp_store").chmod(0o755)
    with pytest.raises(OperationError, match="restrict") as error:
        backend.operations.resolve(store)
    assert error.value.backend == BackendDetail(
        namespace="file", reason="store_mode_too_open", metadata={"mode": "0755"}
    )
    (tmp_path / ".csp_store").chmod(0o700)
    revision = tmp_path / ".csp_store/crafts" / ID / "revisions" / selected(bundle()).removeprefix("sha256:")
    (revision / "CRAFT.md").write_text("bad")
    backend.operations.resolve(store)
    monkeypatch.setattr(StoreFiles, "read", original)
    with pytest.raises(OperationError):
        backend.operations.fetch(CraftUri(store, ID))


def test_bounded_read_and_factory(tmp_path: Path) -> None:
    """Bound file reads and retain one provider set per registration."""
    store = seed(tmp_path)
    factory = BackendFactory()
    assert factory.file(roots=(tmp_path,)) is factory.file(roots=(tmp_path,))
    with pytest.raises(ValueError, match="registration"):
        factory.file(roots=(tmp_path / "different",))
    with pytest.raises(ValueError, match="at least one"):
        FileStores(())
    with FileStores((tmp_path,)).open(store) as files, pytest.raises(CspError, match="bounded"):
        files.read("README.md", 1)


def test_fetch_lists_only_requested_craft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Single-Craft retrieval never enumerates another Craft's directory."""
    store = seed(tmp_path, bundle())
    install(tmp_path, bundle("other", OTHER_ID))
    paths = []
    entries = StoreFiles.entries

    def observed(self: StoreFiles, prefix: str = "") -> dict:
        paths.append(prefix)
        return entries(self, prefix)

    monkeypatch.setattr(StoreFiles, "entries", observed)
    BackendFactory().file(roots=(tmp_path,)).operations.fetch(CraftUri(store, ID))
    assert paths
    assert all(prefix.startswith(f"crafts/{ID}/") for prefix in paths)


@pytest.mark.parametrize("missing", ["root", "store"])
def test_absent_stores_are_not_found(tmp_path: Path, missing: str) -> None:
    """Missing store boundaries differ from damaged documents inside existing stores."""
    root = tmp_path / "absent"
    if missing == "store":
        root.mkdir()
    store = StoreUri("csp+" + root.as_uri())
    operations = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    assert operations.resolve is not None
    assert operations.publish is not None
    for action in (
        lambda: operations.resolve(store),
        lambda: operations.fetch(CraftUri(store, ID)),
        lambda: operations.publish(CraftUri(store, ID), bundle()),
    ):
        with pytest.raises(OperationError) as error:
            action()
        assert error.value.code == "NotFound"
        assert error.value.details.resource.kind == "store"
    assert operations.search is not None
    result = operations.search(SearchRequest(stores=(store,)))
    assert result.errors[0].code == "NotFound"


def test_missing_document_in_existing_store_is_corrupt(tmp_path: Path) -> None:
    """An absent required document does not turn an existing store into NotFound."""
    store = seed(tmp_path)
    (tmp_path / ".csp_store/csp_store.json").unlink()
    resolve = BackendFactory().file(roots=(tmp_path,)).operations.resolve
    assert resolve is not None
    with pytest.raises(OperationError) as error:
        resolve(store)
    assert error.value.code == "InvalidStoredData"


@pytest.mark.parametrize("user_uri", ["a\x01b/c", "a/b\x7f", "a/b/c", "a /b"])
def test_factory_rejects_invalid_users(tmp_path: Path, user_uri: str) -> None:
    """Registration rejects identities that cannot appear in publication records."""
    with pytest.raises(CspError, match="UserUri"):
        BackendFactory().file(roots=(tmp_path,), user_uri=user_uri)


def test_store_lock_translates_only_its_own_filesystem_calls(tmp_path: Path) -> None:
    """A failure in the caller's own work keeps its meaning instead of becoming invalid stored data."""
    store = seed(tmp_path, bundle())
    with pytest.raises(OSError, match="caller failure"), FileStores((tmp_path,)).open(store):
        raise OSError(errno.EIO, "caller failure")


def test_filesystem_root_scope_preserves_the_uri_separator() -> None:
    """The root directory and descendants retain canonical file URI spelling."""
    policy = FileAddressing((Path("/"),))
    assert policy.scope == frozenset({StoreUri("csp+file:///"), "csp+file:///"})
    policy.validate_store(StoreUri("csp+file:///"))
    policy.validate_store(StoreUri("csp+file:///srv/crafts"))
