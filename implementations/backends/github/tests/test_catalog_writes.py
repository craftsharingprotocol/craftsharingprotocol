"""Persisted catalogs track authoritative writes and recover from invalid projections."""

import json

import pytest
from csp_sdk.backend import LifecycleChange, LifecycleClear
from csp_sdk.model.catalog import stored_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri, new_craft_id
from helpers import OTHER_ID, STORE, URI, BackendSetup, revision_files, store_tree

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.repository import Repository
from csp_backend_github.store_reader import StoreReader
from csp_backend_github.testing.fake_github import FakeGitHub

CATALOG = ".csp_store/crafts_catalog.json"


def assert_catalog(api: FakeGitHub) -> None:
    """Compare persisted summaries with a fresh authoritative projection and its binding."""
    repository = Repository(api, GitHubAddressing())
    snapshot = repository.snapshot(STORE)
    expected = StoreReader(repository).catalog(snapshot)
    raw = api.files("alice/store")[CATALOG]
    catalog = json.loads(raw)
    assert catalog["csp_spec"] == "0.19.0"
    assert catalog["store_uri"] == str(STORE)
    assert catalog["crafts"] == {entry.uri.id: stored_summary(entry) for entry in expected}
    message = api.commits[api.repos["alice/store"]["head"]]["message"]
    assert message.splitlines()[-1] == "CSP-Catalog-v1: " + repository.catalog_fingerprint(snapshot, raw)


@pytest.mark.parametrize("object_commit", [False, True])
@pytest.mark.parametrize("operation", ["publish", "update", "deprecate", "clear-deprecate", "revoke", "clear-revoke"])
def test_catalog_and_index_change_atomically(
    setup_backend: BackendSetup, operation: str, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
) -> None:
    """Every Craft write preserves exact metadata, deprecation and revocation summaries."""
    api, backend = setup_backend
    if object_commit:
        monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    original = revision_files("initial-name")
    first = backend.operations.publish(URI, original)
    pinned = CraftUri(STORE, URI.id, first.revision)
    current = backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    current = backend.operations.revoke(pinned, LifecycleChange("Unsafe"), current.index.digest)
    before = api.files("alice/store")

    def before_commit() -> None:
        assert api.files("alice/store") == before

    api.before_patch = before_commit
    state = LifecycleClear("Review complete") if operation.startswith("clear") else LifecycleChange("New reason")
    if operation == "publish":
        backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))
    elif operation == "update":
        backend.operations.update(URI, revision_files("new-name", prior=original), current.index.digest)
    elif operation.endswith("deprecate"):
        backend.operations.deprecate(URI, state, current.index.digest)
    else:
        backend.operations.revoke(pinned, state, current.index.digest)

    assert api.before_patch is None
    assert api.files("alice/store")[CATALOG] != before[CATALOG]
    assert_catalog(api)


@pytest.mark.parametrize("fault", ["missing", "malformed", "incomplete", "array", "legacy"])
@pytest.mark.parametrize("operation", ["publish", "deprecate"])
def test_write_rebuilds_catalog(setup_backend: BackendSetup, fault: str, operation: str) -> None:
    """Missing, malformed and unbound projections cannot lose published neighbors."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))
    tree = store_tree(api)
    if fault == "missing":
        del tree[CATALOG]
    elif fault != "legacy":
        raw = {
            "malformed": b"{",
            "incomplete": dump({"csp_spec": "0.19.0", "store_uri": str(STORE), "crafts": {}}),
            "array": b'{"csp_spec":"0.19.0","crafts":[]}',
        }[fault]
        tree[CATALOG].update(sha=api.blob(raw), size=len(raw))
    else:
        api.commits[api.repos["alice/store"]["head"]]["message"] = "External commit"

    expected = {URI.id, OTHER_ID}
    if operation == "publish":
        new_uri = CraftUri(STORE, new_craft_id())
        api.calls.clear()
        backend.operations.publish(new_uri, revision_files("new-craft", new_uri.id))
        expected.add(new_uri.id)
        assert sum("/git/trees/" in path for path, _, _ in api.calls) == 1
    else:
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)

    assert_catalog(api)
    assert set(json.loads(api.files("alice/store")[CATALOG])["crafts"]) == expected


def test_stale_catalog_rebuilds_names_from_verified_revisions(setup_backend: BackendSetup) -> None:
    """A stale catalog cannot restore a name from a previous revision."""
    api, backend = setup_backend
    original = revision_files("initial-name")
    first = backend.operations.publish(URI, original)
    other = CraftUri(STORE, OTHER_ID)
    other_files = revision_files("other-name", OTHER_ID)
    second = backend.operations.publish(other, other_files)
    stale = api.files("alice/store")[CATALOG]
    backend.operations.update(other, revision_files("shared-name", OTHER_ID, prior=other_files), second.index.digest)
    store_tree(api)[CATALOG].update(sha=api.blob(stale), size=len(stale))

    backend.operations.update(URI, revision_files("shared-name", prior=original), first.index.digest)

    assert_catalog(api)
    summaries = json.loads(api.files("alice/store")[CATALOG])["crafts"]
    assert [entry["default_revision_name"] for entry in summaries.values()] == ["shared-name", "shared-name"]


def test_catalog_preserves_concurrent_neighbor(setup_backend: BackendSetup) -> None:
    """Retry derives both summaries from the winning branch state."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    other = CraftUri(STORE, OTHER_ID)
    api.before_patch = lambda: backend.operations.publish(other, revision_files("other", OTHER_ID))

    backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)

    assert_catalog(api)
    assert set(json.loads(api.files("alice/store")[CATALOG])["crafts"]) == {URI.id, OTHER_ID}
