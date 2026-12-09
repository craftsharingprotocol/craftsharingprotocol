"""Deleting a revision removes its files and keeps its digest reserved in the index."""

import json
import shutil
from pathlib import Path

import pytest
from csp_sdk.backend import DeletionChange, SearchRequest
from csp_sdk.errors import DeletedError, InvalidParameterError, UnavailableError
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.testing import check_delete_revision, check_mutation_rejections
from helpers import ID, OTHER_ID, USER_URI, bundle, seed, selected

from csp_backend_file import transaction
from csp_backend_file.factory import BackendFactory


def _published(tmp_path: Path) -> tuple[CraftUri, Path, RevisionFiles, RevisionFiles]:
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    first = bundle()
    uri = CraftUri(store, ID)
    backend.operations.publish(uri, first)
    index = backend.operations.fetch(uri).index
    current = bundle(prior=first, body="Use a smaller bound.\n")
    backend.operations.update(uri, current, index.digest)
    return uri, tmp_path / ".csp_store" / "crafts" / ID, first, current


def test_delete_revision_contract(tmp_path: Path) -> None:
    """Pass the SDK revision deletion contract and leave only the default revision on disk."""
    uri, craft, first, current = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    old = CraftUri(uri.store, uri.id, selected(first))
    check_delete_revision(backend, backend, old, first, DeletionChange("Leaked a token."))
    remaining = [path.name for path in (craft / "revisions").iterdir()]
    assert remaining == [selected(current).removeprefix("sha256:")]
    stored = json.loads((craft / "craft_index.json").read_text())
    assert stored["revisions"][selected(first)]["deleted"]["reason"] == "Leaked a token."
    assert backend.operations.fetch(uri).index.default_revision_digest == selected(current)


def test_revision_deletion_rejections(tmp_path: Path) -> None:
    """Reject default, stale, unpinned, unlisted and absent deletions without changing the store."""
    uri, _, _, current = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    absent = CraftUri(uri.store, OTHER_ID)
    check_mutation_rejections(backend, backend, uri, current, USER_URI, absent=(absent, bundle(identity=OTHER_ID)))
    index = backend.operations.fetch(uri).index
    with pytest.raises(InvalidParameterError) as default:
        backend.operations.delete_revision(
            CraftUri(uri.store, uri.id, index.default_revision_digest), DeletionChange(), index.digest
        )
    assert default.value.reason == "default_revision_deletion"


def test_republishing_deleted_bytes_fails(tmp_path: Path) -> None:
    """Refuse to bring a deleted digest back through Update."""
    uri, _, first, _ = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    index = backend.operations.fetch(uri).index
    old = CraftUri(uri.store, uri.id, selected(first))
    result = backend.operations.delete_revision(old, DeletionChange(), index.digest)
    with pytest.raises(DeletedError):
        backend.operations.update(uri, first, result.index.digest)
    assert [hit.craft.uri.id for hit in backend.operations.search(SearchRequest(stores=(uri.store,))).hits] == [ID]


def test_revision_deletion_requires_configured_identity(tmp_path: Path) -> None:
    """Record the identity configured for the backend."""
    uri, _, first, _ = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    index = backend.operations.fetch(uri).index
    old = CraftUri(uri.store, uri.id, selected(first))
    result = backend.operations.delete_revision(old, DeletionChange(), index.digest)
    assert result.index.revisions[selected(first)].deleted.by == USER_URI


def test_incomplete_cleanup_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Report failed cleanup and never serve the files left behind."""
    uri, craft, first, _ = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    index = backend.operations.fetch(uri).index
    original = shutil.rmtree

    def failing(path: str, *args: object, **kwargs: object) -> None:
        if path.startswith("revisions/"):
            raise PermissionError("busy")
        original(path, *args, **kwargs)

    monkeypatch.setattr(transaction.shutil, "rmtree", failing)
    old = CraftUri(uri.store, uri.id, selected(first))
    with pytest.raises(UnavailableError, match="revision file cleanup failed"):
        backend.operations.delete_revision(old, DeletionChange(), index.digest)
    assert (craft / "revisions" / selected(first).removeprefix("sha256:")).is_dir()
    with pytest.raises(DeletedError):
        backend.operations.fetch(old)
