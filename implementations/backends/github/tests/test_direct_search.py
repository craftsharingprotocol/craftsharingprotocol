"""Catalog-selected native file search agrees with complete-bundle search."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest, SearchResult
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, catalog_entry
from csp_sdk.toolbox.literal_search import LiteralSearch
from helpers import ID, STORE, URI, revision_files, seed, store_tree

from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.testing.fake_github import FakeGitHub


@pytest.mark.parametrize("query", ["STRASSE", "needle", "absent", "missing STRASSE", "missing needle"])
@pytest.mark.parametrize("target", ["all", "metadata", "content"])
def test_direct_search_matches_complete_bundle_after_restart(tmp_path: Path, query: str, target: str) -> None:
    """Both readers return identical evidence and current state from the same sources."""
    api = FakeGitHub()
    seed(api)
    original = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    original.operations.publish(
        URI, revision_files(extra=File("references/example.txt", "Straße needle\r\nneedle".encode()))
    )
    request = SearchRequest(stores=(STORE,), query=SearchQuery(query), target=target)
    fetched = original.operations.fetch(URI)
    revision = Client(original, MemoryIndexState()).fetch(URI).for_use()
    entry = parse_summary(dump(catalog_entry(str(STORE), fetched.index, revision)))
    hit, skipped = LiteralSearch(request).scan(entry, revision)
    expected = SearchResult(
        hits=() if hit is None else (replace(hit, browser_url=fetched.browser_url),), skipped=skipped
    )
    storage = FilesystemSnapshots(tmp_path)
    storage.read_files = Mock(wraps=storage.read_files)
    factory = BackendFactory(storage)
    direct = factory.github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()
    assert direct.operations.search(request) == expected
    assert direct.operations.search(request) == expected
    assert not any("/git/blobs/" in path for path, _, _ in api.calls)
    assert storage.read_files.call_count == (target != "metadata")


@pytest.mark.parametrize("filename", ["CRAFT.md", "craft_manifest.json"])
def test_direct_search_repairs_corrupt_native_inputs(tmp_path: Path, filename: str) -> None:
    """A corrupt native file is reacquired before any search evidence is returned."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    backend.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    expected = backend.operations.search(request)
    path = next(tmp_path.rglob(filename))
    original = path.read_bytes()
    path.write_bytes(b"damaged")
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    assert restarted.operations.search(request) == expected
    assert path.read_bytes() == original


@pytest.mark.parametrize("fault", ["bytes", "mode"])
def test_direct_search_rejects_invalid_published_payload(tmp_path: Path, fault: str) -> None:
    """Git object consistency cannot hide a mismatch with the CSP manifest."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    first = backend.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    assert backend.operations.search(request).hits
    path = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/CRAFT.md"
    files = api.files("alice/store")
    if fault == "bytes":
        files[path] = files[path].replace(b"bound", b"fault")
    api.seed("alice/store", files)
    if fault == "mode":
        store_tree(api)[path]["mode"] = "100755"
    result = backend.operations.search(request)
    assert not result.hits
    assert result.errors[0].code == "InvalidStoredData"


def test_direct_search_obeys_revocation_and_access(tmp_path: Path) -> None:
    """Retained text cannot override authoritative lifecycle state or permission removal."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    first = backend.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    assert backend.operations.search(request).hits
    backend.operations.revoke(CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), first.index.digest)
    assert not backend.operations.search(request).hits
    api.repos["alice/store"]["read"] = False
    assert backend.operations.search(request).errors


def test_direct_search_without_cache(tmp_path: Path) -> None:
    """The direct reader supports bounded upstream reads without any local persistence."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory().github(
        hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path, cache_enabled=False
    )
    backend.operations.publish(URI, revision_files(extra=File("references/example.txt", b"needle")))
    result = backend.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("needle"), target="content"))
    assert len(result.hits) == 1
    assert not result.errors
    assert list(tmp_path.iterdir()) == []
