"""Deleting a Craft commits a tombstone, removes revision blobs, and requires admin access."""

import json

import pytest
from csp_sdk.backend import DeletionChange, SearchRequest
from csp_sdk.client import Client
from csp_sdk.client.state import MemoryIndexState
from csp_sdk.errors import DeletedError, PermissionDeniedError
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.testing import check_delete
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, revision_files, store_tree

INDEX = f".csp_store/crafts/{ID}/craft_index.json"


def _published(setup: BackendSetup) -> RevisionFiles:
    _, backend = setup
    first = revision_files()
    backend.operations.publish(URI, first)
    current = revision_files("renamed", prior=first)
    backend.operations.update(URI, current, backend.operations.fetch(URI).index.digest)
    return current


def test_delete_contract(setup_backend: BackendSetup) -> None:
    """Pass the SDK deletion contract and leave only the tombstone in the tree."""
    api, backend = setup_backend
    files = _published(setup_backend)
    check_delete(backend, backend, URI, files, DeletionChange("Published to the wrong store."))
    tree = store_tree(api)
    assert [path for path in tree if path.startswith(f".csp_store/crafts/{ID}/") and tree[path]["type"] == "blob"] == [
        INDEX
    ]
    stored = json.loads(api.blobs[tree[INDEX]["sha"]])
    assert set(stored) == {"csp_spec", "id", "updated_at", "deleted"}


def test_verified_client_deletes(setup_backend: BackendSetup) -> None:
    """Delete through the verified client and refuse the Craft afterwards."""
    _, backend = setup_backend
    _published(setup_backend)
    client = Client(backend, MemoryIndexState())
    fetched = client.fetch(URI)
    assert client.deleter is not None
    client.deleter.delete(URI, DeletionChange(), fetched.index.digest)
    with pytest.raises(DeletedError):
        fetched.for_use()


def test_deletion_releases_names_and_leaves_search(setup_backend: BackendSetup) -> None:
    """Free the deleted names and drop the Craft from the catalog."""
    _, backend = setup_backend
    _published(setup_backend)
    backend.operations.delete(URI, DeletionChange(), backend.operations.fetch(URI).index.digest)
    assert backend.operations.search(SearchRequest(stores=(STORE,))).hits == ()
    other = CraftUri(STORE, OTHER_ID)
    backend.operations.publish(other, revision_files("retry-helper", OTHER_ID))
    hits = backend.operations.search(SearchRequest(stores=(STORE,))).hits
    assert [hit.craft.uri.id for hit in hits] == [OTHER_ID]


def test_deletion_requires_admin(setup_backend: BackendSetup) -> None:
    """Refuse a caller with write but not admin access, without committing."""
    api, backend = setup_backend
    _published(setup_backend)
    head = api.repos["alice/store"]["head"]
    api.repos["alice/store"]["admin"] = False
    with pytest.raises(PermissionDeniedError):
        backend.operations.delete(URI, DeletionChange(), backend.operations.fetch(URI).index.digest)
    assert api.repos["alice/store"]["head"] == head


def test_deletion_records_authenticated_actor(setup_backend: BackendSetup) -> None:
    """Record the host identity used to commit the mutation."""
    api, backend = setup_backend
    _published(setup_backend)
    api.actor = "bob"
    result = backend.operations.delete(URI, DeletionChange(), backend.operations.fetch(URI).index.digest)
    assert result.index.deleted.by == "github.com/bob"
