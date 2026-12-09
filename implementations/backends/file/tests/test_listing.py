"""Craft listing pages a file store in name order and pins each traversal's catalog version."""

from pathlib import Path

import pytest
from csp_sdk.backend import CraftListRequest, DeletionChange, LifecycleChange
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model import CraftUri
from helpers import ID, OTHER_ID, USER_URI, bundle, seed

from csp_backend_file.factory import BackendFactory

THIRD_ID = "craft_25t1s1f4d68p7spg3w8ezrrrb6"


def _store(tmp_path: Path) -> tuple[object, CraftUri, CraftUri]:
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    first, second = CraftUri(store, ID), CraftUri(store, OTHER_ID)
    original = bundle("zeta-helper", ID)
    backend.operations.publish(first, original)
    index = backend.operations.fetch(first).index
    backend.operations.update(first, bundle("alpha-helper", ID, prior=original), index.digest)
    backend.operations.publish(second, bundle("mid-helper", OTHER_ID))
    return backend, first, second


def _names(page: object) -> list[str]:
    return [entry.name for entry in page.crafts]  # type: ignore[attr-defined]


def test_pages_follow_current_name_order(tmp_path: Path) -> None:
    """Pages continue in order of current names, so a renamed Craft sorts by its new name."""
    backend, first, _ = _store(tmp_path)
    listing = backend.operations.list_crafts
    page = listing(CraftListRequest(first.store, limit=1))
    assert _names(page) == ["alpha-helper"]
    rest = listing(CraftListRequest(first.store, cursor=page.next_cursor, limit=1))
    assert _names(rest) == ["mid-helper"]
    assert rest.next_cursor is None
    assert page.crafts[0].uri.id == first.id


def test_traversal_uses_the_pinned_snapshot_until_it_is_unavailable(tmp_path: Path) -> None:
    """A fresh cursor serves its pinned catalog; a new request sees the publication."""
    backend, first, _ = _store(tmp_path)
    listing = backend.operations.list_crafts
    page = listing(CraftListRequest(first.store, limit=1))
    backend.operations.publish(CraftUri(first.store, THIRD_ID), bundle("beta-helper", THIRD_ID))
    pinned = listing(CraftListRequest(first.store, cursor=page.next_cursor, limit=1))
    assert _names(pinned) == ["mid-helper"]
    fresh = listing(CraftListRequest(first.store))
    assert _names(fresh) == ["alpha-helper", "beta-helper", "mid-helper"]

    restarted = BackendFactory().file(roots=(tmp_path,))
    with pytest.raises(InvalidParameterError) as caught:
        restarted.operations.list_crafts(CraftListRequest(first.store, cursor=page.next_cursor))
    assert caught.value.reason == ErrorReason.CURSOR_EXPIRED


def test_deleted_crafts_leave_the_listing(tmp_path: Path) -> None:
    """A deleted Craft leaves the listing."""
    backend, first, _ = _store(tmp_path)
    index = backend.operations.fetch(first).index
    backend.operations.delete(first, DeletionChange(), index.digest)
    listing = backend.operations.list_crafts
    assert _names(listing(CraftListRequest(first.store))) == ["mid-helper"]


def test_revoked_default_stays_in_inventory(tmp_path: Path) -> None:
    """Flag the revoked default on its page without changing inventory membership."""
    backend, first, second = _store(tmp_path)
    index = backend.operations.fetch(second).index
    pinned = CraftUri(second.store, second.id, index.default_revision_digest)
    backend.operations.revoke(pinned, LifecycleChange("Superseded"), index.digest)

    listing = backend.operations.list_crafts
    page = listing(CraftListRequest(first.store, limit=1))
    assert _names(page) == ["alpha-helper"]
    assert page.crafts[0].default_revision_revoked is False
    rest = listing(CraftListRequest(first.store, cursor=page.next_cursor, limit=1))
    assert _names(rest) == ["mid-helper"]
    assert rest.crafts[0].default_revision_digest == pinned.digest
    assert rest.crafts[0].default_revision_revoked is True
    assert rest.next_cursor is None
