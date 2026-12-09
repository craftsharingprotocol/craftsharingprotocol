"""Complete projections survive restarts and stay bound to authorized store state."""

import json
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri, StoreUri
from helpers import ID, OTHER_ID, STORE, URI, make_backend, revision_files, seed, store_tree

from csp_backend_github import cli
from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.repository import Repository
from csp_backend_github.store_reader import StoreReader


def test_catalog_reused_hot_and_after_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing queries never rebuilds or persists a filtered catalog."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    other = CraftUri(STORE, OTHER_ID)
    backend.operations.publish(other, revision_files("other-helper", OTHER_ID))
    original = StoreReader.metadata
    builds = []

    def build(reader: StoreReader, snapshot: object, index: object) -> object:
        builds.append(1)
        return original(reader, snapshot, index)

    monkeypatch.setattr(StoreReader, "metadata", build)
    narrow = backend.operations.search(
        SearchRequest(stores=(STORE,), query=SearchQuery("retry"), target="metadata", limit=1)
    )
    assert [hit.craft.uri for hit in narrow.hits] == [URI]
    expected = backend.operations.search(SearchRequest(stores=(STORE,)))
    assert {hit.craft.uri for hit in expected.hits} == {URI, other}
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    assert restarted.operations.search(SearchRequest(stores=(STORE,))) == expected
    assert builds == []
    assert restarted.operations.search(SearchRequest(stores=(STORE,))) == expected


def test_catalog_follows_lifecycle_and_identity_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """New heads and authorization contexts cannot reuse older catalog state."""
    api, backend = make_backend(tmp_path)
    first = backend.operations.publish(URI, revision_files())
    backend.operations.search(SearchRequest(stores=(STORE,)))
    second = backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    result = backend.operations.search(SearchRequest(stores=(STORE,)))
    assert json.loads(result.hits[0].craft.raw)["deprecated"] is True
    backend.operations.revoke(CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), second.index.digest)
    assert backend.operations.search(SearchRequest(stores=(STORE,))).hits == ()
    original = StoreReader.metadata
    builds = []

    def metadata(reader: StoreReader, snapshot: object, index: object) -> object:
        builds.append(1)
        return original(reader, snapshot, index)

    monkeypatch.setattr(StoreReader, "metadata", metadata)
    api.actor = "bob"
    assert backend.operations.search(SearchRequest(stores=(STORE,))).errors == ()
    assert builds == []
    api.repos["alice/store"]["read"] = False
    denied = backend.operations.search(SearchRequest(stores=(STORE,)))
    assert denied.hits == ()
    assert denied.errors


@pytest.mark.parametrize("fault", ["malformed", "incomplete", "wrong-store", "array"])
def test_invalid_cold_catalog_is_rebuilt(tmp_path: Path, fault: str) -> None:
    """An invalid projection cannot establish an empty or foreign store."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    expected = backend.operations.search(SearchRequest(stores=(STORE,)))
    path = ".csp_store/crafts_catalog.json"
    raw = api.files("alice/store")[path]
    data = json.loads(raw)
    if fault == "incomplete":
        data["crafts"] = {}
    elif fault == "wrong-store":
        data["store_uri"] = "csp+https://github.com/bob/store"
    elif fault == "array":
        data = {
            "csp_spec": data["csp_spec"],
            "crafts": [{"id": key, "uri": f"{STORE}#{key}", **value} for key, value in data["crafts"].items()],
        }
    raw = b"{" if fault == "malformed" else dump(data)
    tree = api.trees[api.commits[api.repos["alice/store"]["head"]]["tree"]["sha"]]
    tree[path].update(sha=api.blob(raw), size=len(raw))
    repository = Repository(api, GitHubAddressing())
    snapshot = repository.snapshot(STORE)
    api.commits[snapshot.head]["message"] = "CSP-Catalog-v1: " + repository.catalog_fingerprint(snapshot, raw)
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    assert restarted.operations.search(SearchRequest(stores=(STORE,))) == expected


@pytest.mark.parametrize("fault", ["missing", "unbound", "stale-index"])
def test_catalog_recovery_uses_authoritative_state(tmp_path: Path, fault: str) -> None:
    """Missing bindings and changed source identities require a complete rebuild."""
    api, backend = make_backend(tmp_path)
    first = backend.operations.publish(URI, revision_files())
    expected = backend.operations.search(SearchRequest(stores=(STORE,)))
    path = ".csp_store/crafts_catalog.json"
    head = api.repos["alice/store"]["head"]
    if fault == "missing":
        del store_tree(api)[path]
    elif fault == "unbound":
        api.commits[head]["message"] = "External commit"
    else:
        stale_catalog = store_tree(api)[path].copy()
        stale_binding = api.commits[head]["message"]
        backend.operations.revoke(CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), first.index.digest)
        store_tree(api)[path] = stale_catalog
        api.commits[api.repos["alice/store"]["head"]]["message"] = stale_binding
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)

    result = restarted.operations.search(SearchRequest(stores=(STORE,)))

    assert not result.errors
    if fault == "stale-index":
        assert not result.hits
    else:
        assert result == expected


def test_truncated_catalog_uses_exact_blob_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A truncated GraphQL representation does not invalidate an intact stored catalog."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    read = api.request

    def truncated(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = read(endpoint, method, body)
        if endpoint == "graphql":
            catalog = result["data"]["repository"]["defaultBranchRef"]["target"]["f1"]["object"]
            catalog.update(isTruncated=True, text=None)
        return result

    monkeypatch.setattr(api, "request", truncated)
    api.calls.clear()

    result = backend.operations.search(SearchRequest(stores=(STORE,)))

    assert [hit.craft.uri for hit in result.hits] == [URI]
    assert not result.errors
    blob = store_tree(api)[".csp_store/crafts_catalog.json"]["sha"]
    assert [path for path, _, _ in api.calls] == ["graphql", f"repos/alice/store/git/blobs/{blob}"]


def test_catalogs_do_not_collide_between_stores(tmp_path: Path) -> None:
    """A shared Craft ID has independent catalog identity in each store."""
    api, backend = make_backend(tmp_path)
    seed(api, "bob/store")
    other = StoreUri("csp+https://github.com/bob/store")
    backend.operations.publish(URI, revision_files())
    backend.operations.publish(CraftUri(other, ID), revision_files("other-helper"))
    result = backend.operations.search(SearchRequest(stores=(STORE, other)))
    assert {hit.craft.uri.store for hit in result.hits} == {STORE, other}


def test_cli_cache_reset_removes_only_local_cache_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reset command makes restart rebuild all projections from store state."""
    cold = FilesystemSnapshots(tmp_path)
    key = json.dumps(["github.com", "repos/alice/store", "snapshot", "search-v1"])
    cold.put(key, b"cache")
    neighbor = tmp_path / "unrelated.txt"
    neighbor.write_text("keep")
    legacy = tmp_path / "objects.sqlite3"
    legacy.write_bytes(b"unused legacy cache")
    monkeypatch.setenv("CSP_GITHUB_CACHE_MAX_BYTES", "invalid")
    monkeypatch.setenv("CSP_GITHUB_CACHE_MAX_ENTRIES", "0")
    monkeypatch.setenv("CSP_GITHUB_CACHE_MAX_ENTRY_BYTES", "-1")
    assert cli.main(["cache-clear", "--cache-dir", str(tmp_path)]) == 0
    assert cold.get(key) is None
    assert neighbor.read_text() == "keep"
    assert legacy.read_bytes() == b"unused legacy cache"
