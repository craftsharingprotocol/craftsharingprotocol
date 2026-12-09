"""Filesystem integration preserves remote authority and native data-model bytes."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import create_autospec

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.toolbox.file_store import FileStoreReader
from helpers import ID, OTHER_ID, STORE, URI, revision_files, seed

from csp_backend_github import store_reader
from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.testing.fake_github import FakeGitHub

RESTART_PREPARATIONS = 2


@pytest.fixture
def native(tmp_path: Path) -> tuple:
    """Compose the inactive filesystem implementation with production operations."""
    api = FakeGitHub()
    seed(api)
    factory = BackendFactory(FilesystemSnapshots(tmp_path))
    roles = factory.github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    roles.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    return api, roles, factory


@pytest.mark.parametrize("target", ["metadata", "content", "all"])
@pytest.mark.parametrize("restart", [False, True])
def test_native_search_returns_identical_results_with_one_validation(
    native: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, *, restart: bool
) -> None:
    """Complete native caches need one current host check, including after restart."""
    api, roles, _factory = native
    query = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target=target)
    monkeypatch.setattr(
        store_reader, "_pack", lambda *_args: pytest.fail("native reader serialized a bundle"), raising=False
    )
    expected = roles.operations.search(query)
    assert expected.hits
    if restart:
        factory = BackendFactory(FilesystemSnapshots(tmp_path))
        roles = factory.github(hosts=("github.com",), apis={"github.com": api})
    api.calls.clear()
    assert roles.operations.search(query) == expected
    assert [path for path, _, _ in api.calls] == ["graphql"]
    assert not list(tmp_path.rglob("*.sqlite3"))
    if target == "metadata":
        assert not list(tmp_path.rglob("support.md"))
    else:
        payload = next(tmp_path.rglob("CRAFT.md"))
        assert payload.read_bytes() == revision_files().get("CRAFT.md").content


@pytest.mark.parametrize("restart", [False, True])
def test_native_content_search_excludes_frontmatter(native: tuple, tmp_path: Path, *, restart: bool) -> None:
    """Prepared and restored caches preserve the Markdown body boundary and source lines."""
    api, backend, _factory = native
    query = SearchRequest(stores=(STORE,), query=SearchQuery("Transient failures"), target="content")
    assert backend.operations.search(query).hits == ()
    if restart:
        backend = BackendFactory(FilesystemSnapshots(tmp_path)).github(
            hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path
        )
    assert backend.operations.search(query).hits == ()
    body_query = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    result = backend.operations.search(body_query)
    match = result.hits[0].matches[0]
    expected_line = revision_files().get("CRAFT.md").content.decode().splitlines().index("Use a bound.") + 1
    assert match.path == "CRAFT.md"
    assert match.start_line == match.end_line == expected_line


def test_native_hot_objects_reused_and_restart_reverifies_files(
    native: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verified objects live in memory; the durable representation stays native files."""
    api, roles, _factory = native
    prepared = create_autospec(FileStoreReader.search_content, side_effect=FileStoreReader.search_content)
    monkeypatch.setattr(FileStoreReader, "search_content", prepared)
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    expected = roles.operations.search(request)
    assert roles.operations.search(request) == expected
    assert prepared.call_count == 1
    restarted = BackendFactory(FilesystemSnapshots(tmp_path))
    fresh = restarted.github(hosts=("github.com",), apis={"github.com": api})
    assert fresh.operations.search(request) == expected
    monkeypatch.setattr(
        FilesystemSnapshots, "read_file", lambda *_args, **_kwargs: pytest.fail("hot native bytes reached disk")
    )
    assert fresh.operations.search(request) == expected
    assert prepared.call_count == RESTART_PREPARATIONS
    assert not list(tmp_path.rglob("*.sqlite3"))


@pytest.mark.parametrize("filename", ["craft_manifest.json", "CRAFT.md", "support.md"])
@pytest.mark.parametrize("fault", ["bytes", "mode", "missing"])
def test_native_corruption_rebuilds_from_authoritative_objects(
    native: tuple, tmp_path: Path, filename: str, fault: str
) -> None:
    """A restarted fetch repairs the selected native file from authoritative objects."""
    api, roles, _factory = native
    expected = roles.operations.fetch(URI)
    pinned = replace(URI, digest=expected.index.default_revision_digest)
    relative = "references/support.md" if filename == "support.md" else filename
    expected_file = roles.operations.fetch_file(pinned, relative)
    path = next(tmp_path.rglob(filename))
    content = path.read_bytes()
    if fault == "bytes":
        path.write_bytes(b"corrupted native bytes")
    elif fault == "mode":
        path.chmod(0o700)
    else:
        path.unlink()
    restarted = BackendFactory(FilesystemSnapshots(tmp_path))
    fresh = restarted.github(hosts=("github.com",), apis={"github.com": api})
    api.calls.clear()
    assert fresh.operations.fetch(URI) == expected
    assert fresh.operations.fetch_file(pinned, relative) == expected_file
    assert any(
        "/git/blobs/" in target or (body and body.get("query", "").startswith("query ReadCraftFiles("))
        for target, _, body in api.calls
    )
    assert path.read_bytes() == content
    assert path.stat().st_mode & 0o111 == 0


def test_native_lifecycle_and_access_stay_authoritative(native: tuple) -> None:
    """Cached files and catalogs cannot override current revocation or permission checks."""
    api, roles, _factory = native
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"))
    first = roles.operations.fetch(URI)
    assert roles.operations.search(request).hits
    writer = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
    writer.operations.revoke(
        CraftUri(STORE, ID, first.index.default_revision_digest), LifecycleChange("Unsafe"), first.index.digest
    )
    assert roles.operations.search(request).hits == ()
    api.repos["alice/store"]["read"] = False
    assert roles.operations.search(request).errors


def test_native_multi_store_search_keeps_global_limits_and_failures(native: tuple) -> None:
    """One native snapshot per store retains the complete-scope search contract."""
    api, roles, _factory = native
    other = StoreUri("csp+https://github.com/bob/store")
    seed(api, "bob/store")
    roles.operations.publish(CraftUri(other, OTHER_ID), revision_files("other", OTHER_ID))
    request = SearchRequest(stores=(STORE, other), query=SearchQuery("bound"), limit=1)
    expected = roles.operations.search(request)
    api.calls.clear()
    assert roles.operations.search(request) == expected
    assert expected.skipped
    assert [path for path, _, _ in api.calls] == ["graphql", "graphql"]
    api.repos["bob/store"]["read"] = False
    result = roles.operations.search(replace(request, limit=10))
    assert [hit.craft.uri for hit in result.hits] == [URI]
    assert result.errors[0].store == other


def test_native_reuses_unchanged_revision_after_unrelated_publication(
    native: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing another Craft does not invalidate the existing verified revision."""
    _, roles, _factory = native
    roles.operations.fetch(URI)
    revision = FileStoreReader.revision
    identities = []

    def counted(reader: FileStoreReader, index: object, digest: str) -> object:
        identities.append(index.id)
        return revision(reader, index, digest)

    monkeypatch.setattr(FileStoreReader, "revision", counted)
    roles.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))
    assert roles.operations.fetch(URI).index.id == ID
    assert ID not in identities
