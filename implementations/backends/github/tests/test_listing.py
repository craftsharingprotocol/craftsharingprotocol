"""Craft listing decodes each catalog version once and pins it for a traversal."""

from pathlib import Path

import pytest
from csp_sdk.backend import CraftListRequest
from csp_sdk.model.identity import CraftUri
from helpers import ID, OTHER_ID, STORE, URI, make_backend, revision_files

from csp_backend_github.factory import BackendFactory
from csp_backend_github.store_reader import StoreReader


def _two_crafts(tmp_path: Path) -> tuple[object, object]:
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files("zeta-helper"))
    roles.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("alpha-helper", OTHER_ID))
    return api, roles


def test_continuation_pages_make_no_github_calls(tmp_path: Path) -> None:
    """A fresh cursor serves its pinned catalog version from the process cache."""
    api, roles = _two_crafts(tmp_path)
    listing = roles.operations.list_crafts
    first = listing(CraftListRequest(STORE, limit=1))
    assert [entry.name for entry in first.crafts] == ["alpha-helper"]
    api.calls.clear()
    second = listing(CraftListRequest(STORE, cursor=first.next_cursor, limit=1))
    assert [entry.uri.id for entry in second.crafts] == [ID]
    assert api.calls == []


def test_fresh_requests_check_once_and_reuse_the_decoded_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new listing on an unchanged commit costs one freshness query and no catalog decode."""
    api, roles = _two_crafts(tmp_path)
    api.credential_key = lambda: None
    listing = roles.operations.list_crafts
    listing(CraftListRequest(STORE))
    monkeypatch.setattr(StoreReader, "search_catalog", lambda *_args: pytest.fail("catalog decoded again"))
    api.calls.clear()
    found = listing(CraftListRequest(STORE, limit=1))
    assert [entry.name for entry in found.crafts] == ["alpha-helper"]
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_a_new_traversal_reads_the_updated_catalog(tmp_path: Path) -> None:
    """Publishing selects a new commit, so a fresh listing reads the new catalog."""
    api, roles = _two_crafts(tmp_path)
    listing = roles.operations.list_crafts
    page = listing(CraftListRequest(STORE, limit=1))
    original_head = api.repos["alice/store"]["head"]
    assert [entry.name for entry in page.crafts] == ["alpha-helper"]
    index = roles.operations.fetch(URI).index
    roles.operations.update(URI, revision_files("beta-helper", prior=revision_files("zeta-helper")), index.digest)
    after = listing(CraftListRequest(STORE))
    assert [entry.name for entry in after.crafts] == ["alpha-helper", "beta-helper"]
    old = listing(CraftListRequest(STORE, limit=1, cursor=page.next_cursor)).crafts[0]
    assert old.name == "zeta-helper"
    assert f"/blob/{original_head}/" in old.browser_url
    assert f"/{old.default_revision_digest.removeprefix('sha256:')}/CRAFT.md" in old.browser_url


@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "restart"])
def test_listing_reads_only_the_persisted_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, restart: bool
) -> None:
    """A listing reads crafts_catalog.json in one query and opens no Craft index or revision."""
    api, roles = _two_crafts(tmp_path)
    if restart:
        roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    monkeypatch.setattr(StoreReader, "metadata", lambda *_args: pytest.fail("catalog rebuilt from indexes"))
    api.calls.clear()
    listed = roles.operations.list_crafts(CraftListRequest(STORE))
    assert [entry.name for entry in listed.crafts] == ["alpha-helper", "zeta-helper"]
    queries = [body["query"] for path, _, body in api.calls if path == "graphql"]
    assert len(queries) == len(api.calls) == 1
    assert "crafts_catalog.json" in queries[0]
    assert "craft_index.json" not in queries[0]
    assert "CRAFT.md" not in queries[0]
