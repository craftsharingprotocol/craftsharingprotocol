"""Verified search evidence, bounded results, explicit scope and per-store failures."""

import os
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_sdk.backend import LifecycleChange, LifecycleClear, ResultLimit, SearchQuery, SearchRequest, StoreAddressing
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.testing import check_search
from csp_sdk.toolbox.cache import ProjectionCache
from helpers import ID, OTHER_ID, USER_URI, bundle, install, seed, selected

from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import FileStores, StoreFiles
from csp_backend_file.search import FileSearch


def test_search_uses_injected_default_scope(tmp_path: Path) -> None:
    """Explicit scope bypasses store search; unscoped search calls its collaborator."""
    store = seed(tmp_path, bundle())
    calls = []

    def store_uris() -> tuple[StoreUri, ...]:
        calls.append(True)
        return ()

    search = FileSearch(FileStores((tmp_path,)), store_uris, ProjectionCache(), ProjectionCache())
    assert search.search(SearchRequest()).hits == ()
    assert calls == [True]
    assert len(search.search(SearchRequest(stores=(store,))).hits) == 1
    assert calls == [True]


def test_filters_and_payload_independence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Metadata-only queries use verified metadata without opening payloads."""
    store = seed(tmp_path, bundle())
    install(tmp_path, bundle("another", OTHER_ID))
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.search is not None
    original = StoreFiles.read

    def read(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        assert "/scripts/" not in path
        assert "/references/" not in path
        return original(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", read)
    request = SearchRequest(
        query=SearchQuery("BOUND"), target="metadata", author=USER_URI, kind="procedure", tag="retry", craft_id=ID
    )
    result = check_search(backend, request, (CraftUri(store, ID),))
    assert [hit.craft.uri for hit in result.hits] == [CraftUri(store, ID)]
    assert result.hits[0].matches
    assert result.errors == ()
    for change in (
        {"query": SearchQuery("unmatched")},
        {"author": "example.com/bob"},
        {"kind": "insight"},
        {"tag": "other"},
        {"query": SearchQuery("Use a bound", match="phrase")},
    ):
        assert backend.operations.search(replace(request, **change)).hits == ()


def test_registered_scope_and_duplicate_ids(tmp_path: Path) -> None:
    """Distinct stores retain duplicate Craft IDs and never grant unregistered access."""
    roots = tmp_path / "one", tmp_path / "two"
    stores = tuple(seed(root, bundle()) for root in roots)
    backend = BackendFactory().file(roots=roots)
    assert backend.operations.search is not None
    result = backend.operations.search(SearchRequest())
    assert {hit.craft.uri for hit in result.hits} == {CraftUri(store, ID) for store in stores}
    alias = StoreUri("csp+FILE://LOCALHOST" + str(stores[0]).removeprefix("csp+file://"))
    scoped = backend.operations.search(SearchRequest(stores=(alias,)))
    assert [hit.craft.uri for hit in scoped.hits] == [CraftUri(stores[0], ID)]
    with pytest.raises(OperationError) as out_of_scope:
        backend.operations.search(SearchRequest(stores=(StoreUri("csp+file:///not-registered/store"),)))
    assert out_of_scope.value.code == "InvalidParameter"
    assert out_of_scope.value.reason == "backend_scope_mismatch"
    with pytest.raises(OperationError) as error:
        backend.operations.search(SearchRequest(stores=(StoreUri("csp+https://github.com/alice/store"),)))
    assert error.value.code == "InvalidParameter"


@pytest.mark.parametrize("invalid", ["csp+file:///not-registered/store", "csp+https://github.com/alice/store"])
def test_all_explicit_scopes_are_validated_before_reads(tmp_path: Path, invalid: str) -> None:
    """A later invalid scope fails before an earlier valid store is opened."""
    stores = FileStores((tmp_path,))
    stores.open = Mock(side_effect=AssertionError("store opened before scope validation"))
    search = FileSearch(stores, lambda: (), ProjectionCache(), ProjectionCache())
    with pytest.raises(OperationError) as error:
        search.search(SearchRequest(stores=(StoreUri("csp+" + tmp_path.as_uri()), StoreUri(invalid))))
    assert error.value.code == "InvalidParameter"
    assert error.value.reason == "backend_scope_mismatch"
    stores.open.assert_not_called()


def test_bounds_partial_failures_and_fresh_access(tmp_path: Path) -> None:
    """Retain failures beyond the result limit and revalidate access on every call."""
    root = tmp_path / "good"
    store = seed(root, bundle())
    install(root, bundle("another", OTHER_ID))
    bad_root = tmp_path / "bad"
    bad = seed(bad_root)
    (bad_root / ".csp_store/csp_store.json").write_text("invalid")
    backend = BackendFactory().file(roots=(root, bad_root), user_uri=USER_URI)
    assert backend.operations.search is not None
    assert backend.operations.deprecate is not None
    first = backend.operations.search(SearchRequest(limit=1))
    assert len(first.hits) == 1
    assert first.skipped == (ResultLimit(),)
    assert first.errors[0].store == bad
    uri = first.hits[0].craft.uri
    index = backend.operations.fetch(uri).index
    backend.operations.deprecate(uri, LifecycleChange("Old"), index.digest)
    fresh = backend.operations.search(SearchRequest())
    assert fresh.hits[-1].craft.uri == uri
    assert {hit.craft.uri for hit in fresh.hits} == {CraftUri(store, ID), CraftUri(store, OTHER_ID)}
    (root / ".csp_store").chmod(0o755)
    denied = backend.operations.search(SearchRequest(stores=(store, bad)))
    assert denied.hits == ()
    assert any(error.code == "PermissionDenied" and error.store == store for error in denied.errors)


def test_content_evidence_and_corrupt_store_discard(tmp_path: Path) -> None:
    """Search verified payload bytes and discard a store with any corrupt selected revision."""
    files = bundle()
    store = seed(tmp_path, files)
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.search is not None
    request = SearchRequest(query=SearchQuery("Use a bound"), target="content")
    result = backend.operations.search(request)
    assert result.hits[0].craft.uri == CraftUri(store, ID)
    assert result.hits[0].matches[0].path == "CRAFT.md"
    expected_line = files.get("CRAFT.md").content.splitlines().index(b"Use a bound.") + 1
    assert result.hits[0].matches[0].start_line == result.hits[0].matches[0].end_line == expected_line
    assert backend.operations.search(replace(request, query=SearchQuery("Transient failures"))).hits == ()
    assert backend.operations.search(replace(request, query=SearchQuery("sha256"))).hits == ()
    revision = install(tmp_path, bundle("another", OTHER_ID))
    (revision / "CRAFT.md").write_text("tampered")
    broken = backend.operations.search(request)
    assert broken.hits == ()
    assert broken.errors[0].code == "InvalidStoredData"


@pytest.mark.parametrize("craft_id", [None, ID], ids=["browse", "craft-id"])
def test_revocation_filter_and_stdio_search(tmp_path: Path, craft_id: str | None) -> None:
    """Exclude revoked current revisions through direct backend and a real RPC client."""
    store = seed(tmp_path, bundle())
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    assert backend.operations.revoke is not None
    assert backend.operations.search is not None
    uri = CraftUri(store, ID, selected(bundle()))
    current = backend.operations.fetch(uri).index
    backend.operations.revoke(uri, LifecycleChange("Unsafe"), current.digest)
    request = SearchRequest(craft_id=craft_id)
    assert backend.operations.search(request).hits == ()
    registration = StdioRegistration(
        addressing=StoreAddressing(store),
        command=(sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(tmp_path)),
    )
    with connect_stdio({"file": registration}, MemoryIndexState()) as client:
        assert client.search is not None
        assert client.search.search(request).hits == ()
        current = backend.operations.fetch(uri).index
        backend.operations.revoke(uri, LifecycleClear("Review complete"), current.digest)
        assert client.search.search(SearchRequest(craft_id=OTHER_ID)).hits == ()
        result = client.search.search(request)
        assert [hit.craft.uri for hit in result.hits] == [CraftUri(store, ID)]


def test_keyword_and_phrase_search_direct_and_stdio(tmp_path: Path) -> None:
    """Direct and RPC consumers share keyword defaults and explicit phrase matching."""
    store = seed(tmp_path, bundle())
    backend = BackendFactory().file(roots=(tmp_path,))
    registration = StdioRegistration(
        addressing=StoreAddressing(store),
        command=(sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(tmp_path)),
    )
    with connect_stdio({"file": registration}, MemoryIndexState()) as client:
        assert client.search is not None
        for search in (backend.operations.search, client.search.search):
            assert search is not None
            request = SearchRequest(stores=(store,), query=SearchQuery("missing BOUND"))
            assert [hit.craft.uri for hit in search(request).hits] == [CraftUri(store, ID)]
            phrase = replace(request, query=SearchQuery("missing BOUND", match="phrase"))
            assert search(phrase).hits == ()
            content = replace(request, query=SearchQuery("missing Use"))
            assert search(content).hits == ()
            assert search(replace(content, target="content")).hits


def test_large_craft_document_keeps_metadata_search_bounded(tmp_path: Path) -> None:
    """Verify a Craft body above the text-search limit while retaining metadata results."""
    files = bundle(body="x" * (1024 * 1024))
    store = seed(tmp_path, files)
    backend = BackendFactory().file(roots=(tmp_path,))
    assert backend.operations.search is not None
    fetched = backend.operations.fetch(CraftUri(store, ID))
    assert fetched.files.get("CRAFT.md") == files.get("CRAFT.md")
    result = check_search(backend, SearchRequest(query=SearchQuery("Bound"), target="metadata"), (CraftUri(store, ID),))
    assert result.skipped == ()


def test_warm_search_reuses_verified_revision_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Warm searches recheck indices and access while avoiding unchanged payload reads."""
    store = seed(tmp_path, bundle())
    search = BackendFactory().file(roots=(tmp_path,)).operations.search
    assert search is not None
    paths = []
    original = StoreFiles.read

    def read(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        paths.append(path)
        return original(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", read)
    request = SearchRequest(stores=(store,), query=SearchQuery("Use a bound"), target="content")
    first = search(request)
    assert first.hits
    paths.clear()
    assert search(request) == first
    assert paths == ["csp_store.json", f"crafts/{ID}/craft_index.json"]


@pytest.mark.parametrize("fault", ["payload", "extra", "manifest"])
def test_warm_search_invalidates_changed_revisions(tmp_path: Path, fault: str) -> None:
    """Payload edits invalidate cached content even when size and mtime are restored."""
    original = bundle()
    store = seed(tmp_path, original)
    search = BackendFactory().file(roots=(tmp_path,)).operations.search
    assert search is not None
    request = SearchRequest(stores=(store,), query=SearchQuery("Use a bound"), target="content")
    assert search(request).hits
    revision = tmp_path / ".csp_store/crafts" / ID / "revisions" / selected(original).removeprefix("sha256:")
    if fault == "extra":
        (revision / "extra").mkdir()
    else:
        path = revision / ("references/notes.md" if fault == "payload" else "craft_manifest.json")
        before = path.stat()
        path.write_bytes(path.read_bytes()[::-1])
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    result = search(request)
    assert result.hits == ()
    assert result.errors[0].code == "InvalidStoredData"


def test_search_discards_results_after_midscan_access_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Descriptor reads cannot expose tentative results after store access is revoked."""
    store = seed(tmp_path, bundle())
    search = BackendFactory().file(roots=(tmp_path,)).operations.search
    assert search is not None
    original = StoreFiles.read

    def read(self: StoreFiles, path: str, maximum: int = 1048576) -> File:
        result = original(self, path, maximum)
        if path.endswith("scripts/run.sh"):
            (tmp_path / ".csp_store").chmod(0o755)
        return result

    monkeypatch.setattr(StoreFiles, "read", read)
    result = search(SearchRequest(stores=(store,), query=SearchQuery("Use"), target="content"))
    assert result.hits == ()
    assert result.errors[0].code == "PermissionDenied"
