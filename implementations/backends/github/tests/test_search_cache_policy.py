"""Cached search inputs never replace current authorization or publication checks."""

import json
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri
from csp_sdk.toolbox.cache import HotCache, ProjectionCache
from helpers import ID, STORE, URI, revision_files, seed

from csp_backend_github.factory import BackendFactory
from csp_backend_github.store_reader import StoreReader
from csp_backend_github.testing.fake_github import FakeGitHub

REQUEST = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="all")


def evict_blobs(directory: Path) -> None:
    """Remove retained source files while keeping snapshot hints and catalogs."""
    for path in (directory / "snapshots").rglob("*"):
        if path.is_file() and ".csp_store" in path.parts and path.name != "crafts_catalog.json":
            path.unlink()


@pytest.fixture
def cached(tmp_path: Path) -> tuple:
    """Warm the production cache with a verified search."""
    api = FakeGitHub()
    seed(api)
    roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    roles.operations.publish(URI, revision_files())
    assert roles.operations.search(REQUEST).hits
    api.calls.clear()
    return api, roles


def test_every_cached_search_checks_current_state(cached: tuple) -> None:
    """Every successful cache hit still checks current access and repository state."""
    api, roles = cached
    for _ in range(3):
        assert roles.operations.search(REQUEST).hits
    assert [path for path, _, _ in api.calls] == ["graphql"] * 3


def test_disk_eviction_keeps_complete_hot_search_usable(cached: tuple, tmp_path: Path) -> None:
    """Verified hot objects remain reusable after persisted files are evicted."""
    api, roles = cached
    evict_blobs(tmp_path)
    assert roles.operations.search(REQUEST).hits
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_missing_objects_in_all_cache_tiers_require_fresh_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absent immutable inputs are reacquired from the authorized source."""
    monkeypatch.setattr(
        "csp_backend_github.factory.HotCache", lambda *args, **options: HotCache(*args, **{**options, "max_bytes": 0})
    )
    monkeypatch.setattr(
        "csp_backend_github.factory.ProjectionCache",
        lambda *args, **options: ProjectionCache(*args, **{**options, "max_bytes": 0}),
    )
    api = FakeGitHub()
    seed(api)
    roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    roles.operations.publish(URI, revision_files())
    assert roles.operations.search(REQUEST).hits
    evict_blobs(tmp_path)
    api.calls.clear()
    assert roles.operations.search(REQUEST).hits
    assert any("/git/blobs/" in path for path, _, _ in api.calls)


@pytest.mark.parametrize("outcome", ["success", "unknown"])
def test_search_observes_local_mutations(cached: tuple, outcome: str) -> None:
    """Confirmed and uncertain writes are visible on the following search."""
    api, roles = cached
    first = roles.operations.fetch(URI).index
    assert json.loads(roles.operations.search(REQUEST).hits[0].craft.raw)["deprecated"] is False
    api.uncertain = outcome == "unknown"
    if outcome == "unknown":
        with pytest.raises(OperationError):
            roles.operations.deprecate(URI, LifecycleChange("Retired"), first.digest)
    else:
        roles.operations.deprecate(URI, LifecycleChange("Retired"), first.digest)
    assert json.loads(roles.operations.search(REQUEST).hits[0].craft.raw)["deprecated"] is True


def test_cached_search_does_not_bypass_revocation_at_use(cached: tuple) -> None:
    """Current publication state excludes revoked results and blocks their use."""
    api, roles = cached
    index = roles.operations.fetch(URI).index
    writer = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
    writer.operations.revoke(
        CraftUri(STORE, ID, index.default_revision_digest), LifecycleChange("Unsafe"), index.digest
    )
    assert not roles.operations.search(REQUEST).hits
    with pytest.raises(OperationError) as error:
        Client(roles, MemoryIndexState()).fetch(URI).for_use()
    assert error.value.code == "Revoked"


def test_caller_change_during_cached_scan_fails_without_fallback(
    cached: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account switch cannot silently retry search as a different caller."""
    api, roles = cached
    catalog = StoreReader.search_catalog

    def changed(*args: object, **kwargs: object) -> object:
        result = catalog(*args, **kwargs)
        api.actor = "bob"
        return result

    monkeypatch.setattr(StoreReader, "search_catalog", changed)
    with pytest.raises(OperationError) as error:
        roles.operations.search(REQUEST)
    assert error.value.code == "Unauthenticated"
    assert error.value.reason == "authentication_changed"
    assert [path for path, _, _ in api.calls] == ["graphql"]
