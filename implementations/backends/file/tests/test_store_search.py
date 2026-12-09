"""Candidate bounds, canonical file prefixes, fresh access, and real stdio."""

import errno
import json
import sys
from pathlib import Path

import pytest
from csp_sdk.backend import MetadataMatch, SearchRequest, StoreAddressing, StoreSearchQuery, StoreSearchRequest
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftUri
from csp_sdk.model.revision import File
from csp_sdk.testing import check_store_search
from helpers import ID, bundle, seed

from csp_backend_file import store_search
from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import StoreFiles


def test_registered_candidates_and_literal_prefixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only registered candidates appear; store search does not read store contents."""
    roots = tuple(tmp_path / name for name in ("one", "two", "team space"))
    stores = tuple(seed(root) for root in roots)
    seed(tmp_path / "unregistered")
    backend = BackendFactory().file(roots=roots)

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("candidate search read store contents")

    monkeypatch.setattr(StoreFiles, "read", forbidden)
    check_store_search(backend, StoreSearchRequest(), tuple(sorted(stores)))
    check_store_search(backend, StoreSearchRequest(limit=1), tuple(sorted(stores))[:1])
    for store in stores:
        check_store_search(backend, StoreSearchRequest(store_uri_prefix=str(store)[:-1]), (store,))
    check_store_search(backend, StoreSearchRequest(store_uri_prefix="csp+file:///absent/"), ())
    assert backend.operations.search_stores is not None
    with pytest.raises(OperationError):
        backend.operations.search_stores(StoreSearchRequest(store_uri_prefix="csp+https://github.com/"))


@pytest.mark.parametrize("text", ["API resilience", "PLATFORM", "alice", "guidelines"])
def test_metadata_search_filters_before_limit(tmp_path: Path, text: str) -> None:
    """Search metadata keys and values without reading Craft files."""
    unrelated = seed(tmp_path / "a-unrelated")
    store = seed(tmp_path / "b-matching")
    path = tmp_path / "b-matching" / ".csp_store" / "csp_store.json"
    metadata = json.loads(path.read_bytes())
    metadata["description"] = "API resilience patterns"
    metadata["tags"] = ["platform"]
    path.write_text(json.dumps(metadata))
    backend = BackendFactory().file(roots=(tmp_path,))
    expected = (unrelated,) if text in {"alice", "guidelines"} else (store,)
    check_store_search(backend, StoreSearchRequest(limit=1, query=StoreSearchQuery(text)), expected)
    check_store_search(
        backend,
        StoreSearchRequest(store_uri_prefix=str(store), query=StoreSearchQuery(text)),
        (store,),
    )
    check_store_search(backend, StoreSearchRequest(query=StoreSearchQuery("absent")), ())


def test_metadata_search_read_failure_is_not_an_empty_result(tmp_path: Path) -> None:
    """Unreadable metadata fails text search while browsing remains candidate-only."""
    store = seed(tmp_path)
    (tmp_path / ".csp_store" / "csp_store.json").write_bytes(b"\xff")
    backend = BackendFactory().file(roots=(tmp_path,))
    check_store_search(backend, StoreSearchRequest(), (store,))
    with pytest.raises(OperationError) as error:
        backend.operations.search_stores(StoreSearchRequest(query=StoreSearchQuery("text")))
    assert error.value.code == "Unavailable"


def test_search_evidence_reuses_the_metadata_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Extract a sentence without adding metadata or Craft reads."""
    store = seed(tmp_path)
    path = tmp_path / ".csp_store" / "csp_store.json"
    metadata = json.loads(path.read_bytes())
    metadata["description"] = "Other topic. Practical API resilience patterns. More context."
    path.write_text(json.dumps(metadata))
    backend = BackendFactory().file(roots=(tmp_path,))
    read, calls = StoreFiles.read, []

    def counted_read(files: StoreFiles, path: str) -> File:
        calls.append(path)
        return read(files, path)

    monkeypatch.setattr(StoreFiles, "read", counted_read)
    hits = check_store_search(backend, StoreSearchRequest(query=StoreSearchQuery("API resilience")), (store,))
    assert hits[0].match == MetadataMatch("description", "Practical API resilience patterns.")
    assert calls == ["csp_store.json"]


def test_store_search_rechecks_access_and_rejects_redirects(tmp_path: Path) -> None:
    """Permission changes and symlink replacements remove candidates from later calls."""
    root = tmp_path / "store"
    store = seed(root)
    backend = BackendFactory().file(roots=(root,))
    request = StoreSearchRequest()
    check_store_search(backend, request, (store,))
    (root / ".csp_store").chmod(0o755)
    check_store_search(backend, request, ())
    (root / ".csp_store").chmod(0o700)
    check_store_search(backend, request, (store,))
    moved = tmp_path / "moved"
    root.rename(moved)
    root.symlink_to(moved, target_is_directory=True)
    check_store_search(backend, request, ())


def test_store_search_over_stdio(tmp_path: Path) -> None:
    """Advertise store search and accept canonical absolute file prefixes over RPC."""
    store = seed(tmp_path)
    registration = StdioRegistration(
        addressing=StoreAddressing(store),
        command=(sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(tmp_path)),
    )
    with connect_stdio({"file": registration}, MemoryIndexState()) as client:
        assert client.store_search is not None
        assert tuple(hit.store_uri for hit in client.store_search.search(store_uri_prefix=str(store) + "/")) == ()
        assert tuple(hit.store_uri for hit in client.store_search.search(store_uri_prefix=str(store))) == (store,)


def test_recursive_store_search_and_access_share_one_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Find root and nested stores, skip links, and expose new stores without restarting."""
    root = tmp_path / "search"
    root_store = seed(root)
    nested = seed(root / "team space" / "nested", bundle())
    outside = seed(tmp_path / "search-other", bundle())
    seed(root / ".csp_store" / "hidden")
    (root / "link").symlink_to(tmp_path / "search-other", target_is_directory=True)
    backend = BackendFactory().file(roots=(root,))

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("store search read store contents")

    with monkeypatch.context() as scoped:
        scoped.setattr(StoreFiles, "read", forbidden)
        check_store_search(backend, StoreSearchRequest(), tuple(sorted((root_store, nested))))
        fresh = seed(root / "new")
        check_store_search(backend, StoreSearchRequest(), tuple(sorted((root_store, nested, fresh))))
    assert backend.operations.fetch(CraftUri(nested, ID)).uri.store == nested
    with pytest.raises(OperationError, match="outside"):
        backend.operations.fetch(CraftUri(outside, ID))
    assert backend.operations.search is not None
    assert [hit.craft.uri for hit in backend.operations.search(SearchRequest()).hits] == [CraftUri(nested, ID)]


@pytest.mark.parametrize("bound", ["MAX_STORE_SEARCH_ENTRIES", "MAX_DEPTH"])
def test_store_search_bounds_fail_explicitly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: str) -> None:
    """An exhausted traversal budget never masquerades as a complete empty listing."""
    seed(tmp_path / "one" / "two")
    monkeypatch.setattr(store_search, bound, 1)
    search = BackendFactory().file(roots=(tmp_path,)).operations.search_stores
    assert search is not None
    with pytest.raises(OperationError) as error:
        search(StoreSearchRequest())
    assert error.value.code == "Unavailable"


def test_default_search_never_silently_truncates_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Store search can return a bounded subset, while default search reports an oversized scope."""
    stores = tuple(seed(tmp_path / name, bundle()) for name in ("one", "two"))
    monkeypatch.setattr(store_search, "MAX_STORE_SEARCH_LIMIT", 1)
    backend = BackendFactory().file(roots=(tmp_path,))
    check_store_search(backend, StoreSearchRequest(limit=1), (stores[0],))
    assert backend.operations.search is not None
    with pytest.raises(OperationError) as error:
        backend.operations.search(SearchRequest())
    assert error.value.code == "Unavailable"
    assert len(backend.operations.search(SearchRequest(stores=stores)).hits) == len(stores)


def test_store_search_reports_io_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Storage failures must not appear to be successful empty search."""
    backend = BackendFactory().file(roots=(tmp_path,))

    def broken(_fd: int) -> None:
        raise OSError(errno.EIO, "device error")

    monkeypatch.setattr(store_search.os, "scandir", broken)
    assert backend.operations.search_stores is not None
    with pytest.raises(OperationError) as error:
        backend.operations.search_stores(StoreSearchRequest())
    assert error.value.code == "Unavailable"


@pytest.mark.parametrize("name", ["Cafe\u0301", "back\\slash", "line\nbreak"])
def test_store_search_skips_unrepresentable_names(tmp_path: Path, name: str) -> None:
    """Unrelated filesystem names cannot disable search of valid stores."""
    store = seed(tmp_path / "good", bundle())
    (tmp_path / name).mkdir()
    backend = BackendFactory().file(roots=(tmp_path,))
    check_store_search(backend, StoreSearchRequest(), (store,))
    assert backend.operations.search is not None
    result = backend.operations.search(SearchRequest())
    assert [hit.craft.uri for hit in result.hits] == [CraftUri(store, ID)]
    assert result.errors == ()


def test_store_search_budgets_each_root_independently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two individually bounded roots cannot exhaust one shared traversal counter."""
    roots = (tmp_path / "one", tmp_path / "two")
    stores = tuple(seed(root) for root in roots)
    monkeypatch.setattr(store_search, "MAX_STORE_SEARCH_ENTRIES", 1)
    backend = BackendFactory().file(roots=roots)
    check_store_search(backend, StoreSearchRequest(), tuple(sorted(stores)))


@pytest.mark.parametrize("name", [".git", ".hg", ".svn", ".venv", "node_modules", "__pycache__"])
def test_store_search_skips_dependency_and_vcs_trees(tmp_path: Path, name: str) -> None:
    """Implicit search skips dependencies while explicit scopes retain access."""
    expected = seed(tmp_path / "good")
    hidden = seed(tmp_path / name / "hidden", bundle())
    backend = BackendFactory().file(roots=(tmp_path,))
    check_store_search(backend, StoreSearchRequest(), (expected,))
    assert backend.operations.fetch(CraftUri(hidden, ID)).uri.store == hidden
