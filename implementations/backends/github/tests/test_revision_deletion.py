"""Deleting a revision removes its blobs, keeps its record in the index, and requires admin access."""

import hashlib

import pytest
from csp_sdk.backend import DeletionChange
from csp_sdk.client import Client
from csp_sdk.client.state import MemoryIndexState
from csp_sdk.errors import DeletedError, PermissionDeniedError
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.testing import check_delete_revision, check_mutation_rejections
from helpers import ACTOR, ID, OTHER_ID, STORE, URI, BackendSetup, revision_files, store_tree


def _digest(files: RevisionFiles) -> str:
    return "sha256:" + hashlib.sha256(files.get("craft_manifest.json").content).hexdigest()


def _published(setup: BackendSetup) -> tuple[RevisionFiles, RevisionFiles]:
    _, backend = setup
    first = revision_files()
    backend.operations.publish(URI, first)
    current = revision_files("renamed", prior=first)
    backend.operations.update(URI, current, backend.operations.fetch(URI).index.digest)
    return first, current


def test_delete_revision_contract(setup_backend: BackendSetup) -> None:
    """Pass the SDK revision deletion contract and remove only that revision's blobs."""
    api, backend = setup_backend
    first, current = _published(setup_backend)
    old = CraftUri(STORE, ID, _digest(first))
    check_delete_revision(backend, backend, old, first, DeletionChange("Leaked a token."))
    tree = store_tree(api)
    revisions = f".csp_store/crafts/{ID}/revisions/"
    roots = {
        path[len(revisions) :].split("/")[0]
        for path in tree
        if path.startswith(revisions) and "/" in path[len(revisions) :]
    }
    assert roots == {_digest(current).removeprefix("sha256:")}


def test_revision_deletion_rejections(setup_backend: BackendSetup) -> None:
    """Reject default, stale, unpinned, unlisted and absent deletions without committing."""
    _, backend = setup_backend
    _, current = _published(setup_backend)
    absent = CraftUri(STORE, OTHER_ID)
    check_mutation_rejections(backend, backend, URI, current, ACTOR, absent=(absent, revision_files("other", OTHER_ID)))


def test_verified_client_deletes_revision(setup_backend: BackendSetup) -> None:
    """Delete through the verified client, disable the held revision, and keep the Craft."""
    _, backend = setup_backend
    first, _ = _published(setup_backend)
    client = Client(backend, MemoryIndexState())
    old = CraftUri(STORE, ID, _digest(first))
    fetched = client.fetch(old)
    assert client.revision_deleter is not None
    client.revision_deleter.delete_revision(old, DeletionChange(), fetched.index.digest)
    with pytest.raises(DeletedError):
        fetched.for_use()
    assert not client.fetch(URI).deleted


def test_revision_deletion_requires_admin(setup_backend: BackendSetup) -> None:
    """Refuse a caller with write but not admin access, without committing."""
    api, backend = setup_backend
    first, _ = _published(setup_backend)
    head = api.repos["alice/store"]["head"]
    api.repos["alice/store"]["admin"] = False
    old = CraftUri(STORE, ID, _digest(first))
    with pytest.raises(PermissionDeniedError):
        backend.operations.delete_revision(old, DeletionChange(), backend.operations.fetch(URI).index.digest)
    assert api.repos["alice/store"]["head"] == head


def test_revision_deletion_records_authenticated_actor(setup_backend: BackendSetup) -> None:
    """Record the host identity used to commit the mutation."""
    api, backend = setup_backend
    first, _ = _published(setup_backend)
    api.actor = "bob"
    old = CraftUri(STORE, ID, _digest(first))
    result = backend.operations.delete_revision(old, DeletionChange(), backend.operations.fetch(URI).index.digest)
    assert result.index.revisions[old.digest].deleted.by == "github.com/bob"
