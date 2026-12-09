"""Shared file-store error context through POSIX reads and JSON-RPC."""

import errno
import os
from functools import partial
from pathlib import Path

import pytest
from csp_sdk.errors import BackendDetail, OperationError
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from helpers import ID, bundle, seed, selected

from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import TRANSIENT

INVALID_STORED_DATA = 1008
UNAVAILABLE = 1009
PERMISSION_DENIED = 1003


@pytest.mark.parametrize(
    "entrypoint",
    [(transport, method) for transport in ("direct", "rpc") for method in ("crafts/fetch", "crafts/assets/fetch")],
)
@pytest.mark.parametrize(
    "artifact",
    [("craft_manifest.json", "craft_manifest"), ("CRAFT.md", "craft_metadata"), ("scripts/run.sh", "file")],
)
@pytest.mark.parametrize("fault", ["missing", "permission", "bytes", "size"])
def test_stored_read_error_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entrypoint: tuple[str, str], artifact: tuple[str, str], fault: str
) -> None:
    """Read and verification failures identify the same artifact before and after transport."""
    transport, method = entrypoint
    path, kind = artifact
    original = bundle()
    store = seed(tmp_path, original)
    uri = CraftUri(store, ID, selected(original))
    stored = tmp_path / ".csp_store/crafts" / ID / "revisions" / uri.digest[7:] / path
    if fault in {"bytes", "size"}:
        stored.write_bytes(b"x" * (len(stored.read_bytes()) + (fault == "size")))
    original_open = os.open

    def open_file(name: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if name == Path(path).name and fault in {"missing", "permission"}:
            raise (
                FileNotFoundError("private storage path") if fault == "missing" else PermissionError("private account")
            )
        return original_open(name, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", open_file)
    backend = BackendFactory().file(roots=(tmp_path,))
    code = "PermissionDenied" if fault == "permission" else "InvalidStoredData"
    reason = (
        None
        if fault in {"missing", "permission"}
        else "invalid_document"
        if kind == "craft_manifest"
        else "invalid_data"
        if fault == "size"
        else "file_mismatch"
    )
    expected: dict[str, object] = {"resource": {"kind": kind, "path": path}}
    if fault in {"missing", "permission"}:
        expected["backend"] = {"namespace": "file", "reason": "os_error"}
    if reason is not None:
        expected["reason"] = reason
    if kind == "file" and method == "crafts/fetch":
        if transport == "direct":
            assert backend.operations.fetch(uri).files.get("CRAFT.md") == original.get("CRAFT.md")
        else:
            reply = dispatch_line(
                Dispatcher(backend),
                dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": {"craft_uri": str(uri)}}),
            )
            assert isinstance(reply, dict)
            assert "result" in reply
        return
    if transport == "direct":
        assert backend.operations.fetch_file is not None
        action = (
            partial(backend.operations.fetch, uri)
            if method == "crafts/fetch"
            else partial(backend.operations.fetch_file, uri, path)
        )
        with pytest.raises(OperationError) as error:
            action()
        assert error.value.code == code
        assert error.value.public_data() == expected
    else:
        params = {"craft_uri": str(uri)}
        if method == "crafts/assets/fetch":
            params["path"] = "scripts/run.sh" if kind != "file" else path
        reply = dispatch_line(
            Dispatcher(backend), dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        )
        assert isinstance(reply, dict)
        assert reply["error"]["code"] == (PERMISSION_DENIED if code == "PermissionDenied" else INVALID_STORED_DATA)
        assert reply["error"]["data"] == expected
        assert str(stored) not in str(reply)


@pytest.mark.parametrize("method", ["crafts/fetch", "crafts/assets/fetch"])
def test_missing_payload_is_verified_on_request(tmp_path: Path, method: str) -> None:
    """Fetch defers missing supporting bytes; file retrieval reports the declared file."""
    original = bundle()
    store = seed(tmp_path, original)
    uri = CraftUri(store, ID, selected(original))
    revision = tmp_path / ".csp_store/crafts" / ID / "revisions" / uri.digest[7:]
    (revision / "scripts/run.sh").unlink()
    backend = BackendFactory().file(roots=(tmp_path,))
    params = {"craft_uri": str(uri)}
    if method == "crafts/assets/fetch":
        params["path"] = "scripts/run.sh"
    reply = dispatch_line(Dispatcher(backend), dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))
    assert isinstance(reply, dict)
    if method == "crafts/fetch":
        assert "result" in reply
    else:
        assert reply["error"]["code"] == INVALID_STORED_DATA
        assert reply["error"]["data"]["resource"] == {"kind": "file", "path": "scripts/run.sh"}


@pytest.mark.parametrize("transport", ["direct", "rpc"])
@pytest.mark.parametrize("failure", [PermissionError, FileNotFoundError, OSError])
def test_listing_error_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str, failure: type[OSError]
) -> None:
    """A listing failure retains its resource context and never implies an absent Craft."""
    original = bundle()
    store = seed(tmp_path, original)
    uri = CraftUri(store, ID, selected(original))
    backend = BackendFactory().file(roots=(tmp_path,))

    def broken_listing(_fd: int) -> None:
        raise failure("private storage path")

    monkeypatch.setattr(os, "scandir", broken_listing)
    code = "PermissionDenied" if failure is PermissionError else "InvalidStoredData"
    expected = {"resource": {"kind": "craft_index"}, "backend": {"namespace": "file", "reason": "os_error"}}
    if transport == "direct":
        with pytest.raises(OperationError) as error:
            backend.operations.fetch(uri)
        assert error.value.code == code
        assert error.value.public_data() == expected
    else:
        reply = dispatch_line(
            Dispatcher(backend),
            dump({"jsonrpc": "2.0", "id": 1, "method": "crafts/fetch", "params": {"craft_uri": str(uri)}}),
        )
        assert isinstance(reply, dict)
        assert reply["error"]["code"] == (PERMISSION_DENIED if code == "PermissionDenied" else INVALID_STORED_DATA)
        assert reply["error"]["data"] == expected
        assert "private storage path" not in str(reply)


@pytest.mark.parametrize("transport", ["direct", "rpc"])
@pytest.mark.parametrize(
    ("fault", "code"),
    [
        *((fault, "Unavailable") for fault in sorted(TRANSIENT)),
        (errno.ELOOP, "InvalidStoredData"),
        (errno.ENOTDIR, "InvalidStoredData"),
    ],
)
def test_transient_failures_ask_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str, fault: int, code: str
) -> None:
    """Resource exhaustion and I/O faults are retryable; a malformed store layout needs repair."""
    original = bundle()
    store = seed(tmp_path, original)
    uri = CraftUri(store, ID, selected(original))
    backend = BackendFactory().file(roots=(tmp_path,))

    def broken_listing(_fd: int) -> None:
        raise OSError(fault, "private storage path")

    monkeypatch.setattr(os, "scandir", broken_listing)
    expected = {
        "resource": {"kind": "craft_index"},
        "backend": {"namespace": "file", "reason": "os_error", "metadata": {"errno": errno.errorcode[fault]}},
    }
    if transport == "direct":
        with pytest.raises(OperationError) as error:
            backend.operations.fetch(uri)
        assert error.value.code == code
        assert error.value.public_data() == expected
    else:
        reply = dispatch_line(
            Dispatcher(backend),
            dump({"jsonrpc": "2.0", "id": 1, "method": "crafts/fetch", "params": {"craft_uri": str(uri)}}),
        )
        assert isinstance(reply, dict)
        assert reply["error"]["code"] == (UNAVAILABLE if code == "Unavailable" else INVALID_STORED_DATA)
        assert reply["error"]["data"] == expected


def test_native_failures_name_the_posix_error_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The client sees the errno name, never the path or message the operating system attached."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,))

    def broken_listing(_fd: int) -> None:
        raise OSError(errno.EIO, "private storage path")

    monkeypatch.setattr(os, "scandir", broken_listing)
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(CraftUri(store, ID, selected(original)))
    assert error.value.backend == BackendDetail(namespace="file", reason="os_error", metadata={"errno": "EIO"})
    assert "private storage path" not in str(error.value.public_data())
