"""Deleting a Craft removes its revision files and leaves a tombstone that reserves its ID."""

import json
import shutil
from pathlib import Path

import pytest
from csp_sdk.backend import DeletionChange, SearchRequest
from csp_sdk.errors import DeletedError, UnavailableError
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.testing import check_delete
from helpers import ID, OTHER_ID, USER_URI, bundle, seed

from csp_backend_file import transaction
from csp_backend_file.factory import BackendFactory


def _published(tmp_path: Path) -> tuple[CraftUri, Path, RevisionFiles]:
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    first = bundle()
    uri = CraftUri(store, ID)
    backend.operations.publish(uri, first)
    index = backend.operations.fetch(uri).index
    current = bundle("renamed", prior=first)
    backend.operations.update(uri, current, index.digest)
    return uri, tmp_path / ".csp_store" / "crafts" / ID, current


def test_delete_contract(tmp_path: Path) -> None:
    """Pass the SDK deletion contract and leave only the tombstone on disk."""
    uri, craft, files = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    check_delete(backend, backend, uri, files, DeletionChange("Published to the wrong store."))
    assert sorted(path.name for path in craft.iterdir()) == ["craft_index.json"]
    stored = json.loads((craft / "craft_index.json").read_text())
    assert set(stored) == {"csp_spec", "id", "updated_at", "deleted"}


def test_deletion_releases_names_and_leaves_search(tmp_path: Path) -> None:
    """Free the current name and drop the Craft from search."""
    uri, _, _ = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    index = backend.operations.fetch(uri).index
    backend.operations.delete(uri, DeletionChange(), index.digest)
    assert backend.operations.search(SearchRequest(stores=(uri.store,))).hits == ()
    other = CraftUri(uri.store, OTHER_ID)
    backend.operations.publish(other, bundle("retry-helper", OTHER_ID))
    assert [hit.craft.uri.id for hit in backend.operations.search(SearchRequest(stores=(uri.store,))).hits] == [
        OTHER_ID
    ]


def test_deletion_requires_configured_identity(tmp_path: Path) -> None:
    """Record the identity configured for the backend."""
    uri, _, _ = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    index = backend.operations.fetch(uri).index
    result = backend.operations.delete(uri, DeletionChange(), index.digest)
    assert result.index.deleted.by == USER_URI


def test_incomplete_cleanup_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Report failed cleanup and never serve the files left behind."""
    uri, craft, _ = _published(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    index = backend.operations.fetch(uri).index
    original = shutil.rmtree

    def failing(path: str, *args: object, **kwargs: object) -> None:
        if path == "revisions":
            raise PermissionError("busy")
        original(path, *args, **kwargs)

    monkeypatch.setattr(transaction.shutil, "rmtree", failing)
    with pytest.raises(UnavailableError, match="revision file cleanup failed"):
        backend.operations.delete(uri, DeletionChange(), index.digest)
    assert (craft / "revisions").is_dir()
    monkeypatch.undo()
    for digest in index.revisions:
        with pytest.raises(DeletedError):
            backend.operations.fetch_file(CraftUri(uri.store, ID, digest), "CRAFT.md")
    assert backend.operations.search(SearchRequest(stores=(uri.store,))).hits == ()
