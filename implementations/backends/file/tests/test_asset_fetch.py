"""Independent published-file verification and bounded payload reads."""

import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from csp_sdk.backend import FileLink, StoreAddressing
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.client.stdio import RpcAssetRetrieval
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftUri
from csp_sdk.model.errors import CspError
from csp_sdk.model.revision import File
from helpers import ID, bundle, seed, selected

from csp_backend_file import audience
from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import StoreFiles


@pytest.mark.parametrize("mode", [0o770, 0o710])
def test_resolution_reports_os_readers_without_claiming_acl_coverage(tmp_path: Path, mode: int) -> None:
    """A private directory is not proof that only the owner can read it."""
    store = seed(tmp_path, bundle())
    backend = BackendFactory().file(roots=(tmp_path,))
    audience = backend.operations.resolve(store).store_audience
    assert audience is not None
    assert audience.scope == "personal"
    tmp_path.chmod(0o770)
    (tmp_path / ".csp_store").chmod(mode)
    shared = backend.operations.resolve(store).store_audience
    assert shared is not None
    assert shared.scope == "shared"


def test_file_fetch_reads_only_requested_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Independent verification reads metadata and the selected file, never other payloads."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.fetch_file is not None
    read = StoreFiles.read
    paths = []

    def observed(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        paths.append(path)
        return read(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", observed)
    pinned = CraftUri(store, ID, selected(original))
    assert backend.operations.fetch_file(pinned, "scripts/run.sh") == original.get("scripts/run.sh")
    assert not any(path.endswith("references/notes.md") for path in paths)
    assert sum(path.endswith("scripts/run.sh") for path in paths) == 1
    (tmp_path / ".csp_store").chmod(0o755)
    with pytest.raises(OperationError) as error:
        backend.operations.fetch_file(pinned, "scripts/run.sh")
    assert error.value.code == "PermissionDenied"


@pytest.mark.parametrize("path", ["../README.md", "/CRAFT.md", "scripts//run.sh", "craft_index.json"])
def test_file_fetch_rejects_mutable_or_unsafe_paths(tmp_path: Path, path: str) -> None:
    """Only safe immutable bundle paths are valid file retrieval inputs."""
    original = bundle()
    store = seed(tmp_path, original)
    fetch = BackendFactory().file(roots=(tmp_path,)).operations.fetch_file
    assert fetch is not None
    with pytest.raises(OperationError) as error:
        fetch(CraftUri(store, ID, selected(original)), path)
    assert error.value.code == "InvalidParameter"


def test_file_fetch_requires_publication_and_integrity(tmp_path: Path) -> None:
    """Retained bytes do not substitute for publication or manifest verification."""
    original = bundle()
    store = seed(tmp_path, original)
    fetch = BackendFactory().file(roots=(tmp_path,)).operations.fetch_file
    assert fetch is not None
    with pytest.raises(OperationError) as error:
        fetch(CraftUri(store, ID), "CRAFT.md")
    assert error.value.code == "InvalidParameter"
    pinned = CraftUri(store, ID, selected(original))
    with pytest.raises(OperationError) as error:
        fetch(CraftUri(store, ID, "sha256:" + "0" * 64), "CRAFT.md")
    assert error.value.code == "NotFound"
    with pytest.raises(OperationError) as error:
        fetch(pinned, "content/absent.txt")
    assert error.value.code == "NotFound"
    revision = tmp_path / ".csp_store/crafts" / ID / "revisions" / selected(original).removeprefix("sha256:")
    (revision / "scripts/run.sh").write_bytes(b"tampered")
    with pytest.raises(OperationError):
        fetch(pinned, "scripts/run.sh")


def test_fetch_scope_reuses_one_snapshot_and_resets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nested fetch scopes share validated bytes and release them before the next call."""
    original = bundle()
    store = seed(tmp_path, original)
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.fetch_file is not None
    assert backend.operations.fetch_scope is not None
    read = StoreFiles.read
    paths = []

    def observed(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        paths.append(path)
        return read(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", observed)
    pinned = CraftUri(store, ID, selected(original))
    with backend.operations.fetch_scope():
        backend.operations.fetch(pinned)
        with backend.operations.fetch_scope():
            backend.operations.fetch_file(pinned, "scripts/run.sh")
    assert paths.count("csp_store.json") == 1
    assert sum(path.endswith("scripts/run.sh") for path in paths) == 1
    previous_reads = paths.count("csp_store.json")
    backend.operations.fetch_file(pinned, "scripts/run.sh")
    assert paths.count("csp_store.json") == previous_reads + 1


@pytest.mark.parametrize("missing", ["store_metadata", "craft", "revision"])
def test_reserved_path_checks_follow_resource_lookup(tmp_path: Path, missing: str) -> None:
    """A reserved path cannot mask damaged store metadata or missing publications."""
    original = bundle()
    store = seed(tmp_path, original if missing == "revision" else None)
    if missing == "store_metadata":
        (tmp_path / ".csp_store/csp_store.json").unlink()
    fetch = BackendFactory().file(roots=(tmp_path,)).operations.fetch_file
    assert fetch is not None
    with pytest.raises(OperationError) as error:
        fetch(CraftUri(store, ID, "sha256:" + "0" * 64), "craft_index.json")
    if missing == "store_metadata":
        assert error.value.code == "InvalidStoredData"
    else:
        assert error.value.code == "NotFound"
        assert error.value.details.resource.kind == missing


@pytest.mark.parametrize(
    "content", [None, b"# Team craft store\r\n", b"\xff"], ids=["missing", "plain", "invalid_utf8"]
)
def test_resolve_ignores_store_readme(tmp_path: Path, content: bytes | None) -> None:
    """Store resolution accepts missing or arbitrary README documentation."""
    store = seed(tmp_path)
    readme = tmp_path / ".csp_store/README.md"
    if content is None:
        readme.unlink()
    else:
        readme.write_bytes(content)
    resolve = BackendFactory().file(roots=(tmp_path,)).operations.resolve
    assert resolve is not None
    assert resolve(store).store_audience.scope == "personal"
    if content is not None:
        assert readme.read_bytes() == content


@pytest.mark.parametrize(
    ("size", "threshold", "linked"), [(1048575, 1, False), (1048576, 1, True), (1048576, 2, False)]
)
def test_stdio_binary_file_links(tmp_path: Path, size: int, threshold: int, *, linked: bool) -> None:
    """Only eligible binary payloads return pinned file URLs at the configured threshold."""
    original = bundle(payload=b"\xff" * size)
    store = seed(tmp_path / "store space", original)
    pinned = CraftUri(store, ID, selected(original))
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
            "--file-link-min-size",
            str(threshold),
        ),
    )
    with closing(StdioSession(registration)) as session:
        retrieval = RpcAssetRetrieval(session)
        assert retrieval.fetch_asset(pinned, "assets/payload.bin") == original.get("assets/payload.bin")
        result = retrieval.fetch_asset_or_link(pinned, "assets/payload.bin")
        if linked:
            assert isinstance(result, FileLink)
            assert result.craft_uri == pinned
            path = Path(unquote(urlsplit(result.url).path))
            assert path == (
                tmp_path
                / "store space"
                / ".csp_store/crafts"
                / ID
                / "revisions"
                / selected(original).removeprefix("sha256:")
                / "assets/payload.bin"
            )
            assert path.read_bytes() == original.get("assets/payload.bin").content
            assert "%20" in result.url
        else:
            assert result == original.get("assets/payload.bin")
        text_asset = retrieval.fetch_asset_or_link(pinned, "scripts/run.sh")
        assert isinstance(text_asset, File)
        assert text_asset.content == original.get("scripts/run.sh").content
        text_link = session.request(
            "crafts/assets/fetch", {"craft_uri": str(pinned), "path": "scripts/run.sh", "accept": ["url"]}
        )
        asset = text_link["asset"]
        assert set(asset) == {"size", "url"}
        assert asset["size"] == len(text_asset.content)
        assert Path(unquote(urlsplit(asset["url"]).path)).read_bytes() == text_asset.content


@pytest.mark.parametrize("replacement", [None, b"x"])
def test_stdio_local_downloads_retain_manifest_verification(tmp_path: Path, replacement: bytes | None) -> None:
    """Application downloads must pass the same complete revision verification as inline bytes."""
    original = bundle(payload=b"\xff" * 1048576)
    store = seed(tmp_path, original)
    registration = StdioRegistration(
        addressing=StoreAddressing(store),
        command=(sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(tmp_path)),
    )

    def download(link: FileLink) -> bytes:
        path = Path(unquote(urlsplit(link.url).path))
        assert tmp_path in path.parents
        return path.read_bytes() if replacement is None else replacement * link.size

    with connect_stdio({"file": registration}, MemoryIndexState(), download=download) as client:
        if replacement is None:
            verified = client.fetch(CraftUri(store, ID)).for_use()
            assert verified.files.get("assets/payload.bin") == original.get("assets/payload.bin")
        else:
            with pytest.raises(CspError):
                client.fetch(CraftUri(store, ID)).for_use()


def test_acl_uncertainty_omits_audience(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mode bits cannot establish a personal audience when additional grants may exist."""
    store = seed(tmp_path, bundle())
    monkeypatch.setattr(audience, "has_acl", lambda _fd: True)
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.resolve(store).store_audience is None
