"""Listings and metadata search read the persisted catalog and open no Craft index while it is current."""

import json
import shutil
from pathlib import Path

import pytest
from csp_sdk.backend import CraftListRequest, SearchQuery, SearchRequest
from csp_sdk.model import CraftUri
from helpers import ID, OTHER_ID, USER_URI, bundle, seed

from csp_backend_file.factory import BackendFactory
from csp_backend_file.filesystem import StoreFiles

CATALOG = Path(".csp_store") / "crafts_catalog.json"


@pytest.fixture
def index_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every Craft index read by the file backend."""
    reads: list[str] = []
    original = StoreFiles.read

    def read(self: StoreFiles, path: str, maximum: int = 1048576) -> object:
        if path.endswith("craft_index.json"):
            reads.append(path)
        return original(self, path, maximum)

    monkeypatch.setattr(StoreFiles, "read", read)
    return reads


def _published(tmp_path: Path) -> CraftUri:
    store = seed(tmp_path)
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    writer.operations.publish(CraftUri(store, ID), bundle("retry-helper", ID))
    writer.operations.publish(CraftUri(store, OTHER_ID), bundle("alpha-helper", OTHER_ID))
    return CraftUri(store, ID)


def test_a_writable_listing_persists_the_catalog_and_later_reads_skip_indexes(
    tmp_path: Path, index_reads: list[str]
) -> None:
    """The first listing rebuilds and saves the catalog; a fresh backend then reads only that file."""
    uri = _published(tmp_path)
    assert not (tmp_path / CATALOG).exists()
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    first = writer.operations.list_crafts(CraftListRequest(uri.store))
    persisted = json.loads((tmp_path / CATALOG).read_bytes())
    assert persisted["store_uri"] == str(uri.store)
    assert set(persisted["crafts"]) == {ID, OTHER_ID}
    assert all({"id", "uri"}.isdisjoint(summary) for summary in persisted["crafts"].values())
    index_reads.clear()
    fresh = BackendFactory().file(roots=(tmp_path,))
    listed = fresh.operations.list_crafts(CraftListRequest(uri.store))
    found = fresh.operations.search(SearchRequest(stores=(uri.store,), query=SearchQuery("retry")))
    assert [entry.name for entry in listed.crafts] == ["alpha-helper", "retry-helper"]
    assert listed.crafts == first.crafts
    assert ID in {hit.craft.uri.id for hit in found.hits}
    assert index_reads == []


def test_rebuilds_a_catalog_listed_as_an_array(tmp_path: Path, index_reads: list[str]) -> None:
    """A previously persisted projection rebuilds from the authoritative indexes."""
    uri = _published(tmp_path)
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    writer.list_crafts(CraftListRequest(uri.store))
    path = tmp_path / CATALOG
    catalog = json.loads(path.read_bytes())
    summaries = [
        {"id": craft_id, "uri": f"{catalog['store_uri']}#{craft_id}", **summary, "revoked": {}}
        for craft_id, summary in catalog["crafts"].items()
    ]
    for summary in summaries:
        del summary["default_revision_revoked"]
    path.write_text(json.dumps({"csp_spec": catalog["csp_spec"], "crafts": summaries}))
    index_reads.clear()

    listed = writer.list_crafts(CraftListRequest(uri.store))

    assert [entry.default_revision_revoked for entry in listed.crafts] == [False, False]
    assert index_reads
    assert json.loads(path.read_bytes()) == catalog


def test_an_index_changed_outside_the_backend_forces_a_rebuild(tmp_path: Path, index_reads: list[str]) -> None:
    """A Craft index newer than the catalog makes the catalog stale."""
    uri = _published(tmp_path)
    BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations.list_crafts(CraftListRequest(uri.store))
    index = tmp_path / ".csp_store" / "crafts" / ID / "craft_index.json"
    copy = index.with_name("copy.json")
    shutil.copy2(index, copy)
    copy.replace(index)
    index_reads.clear()
    listed = BackendFactory().file(roots=(tmp_path,)).operations.list_crafts(CraftListRequest(uri.store))
    assert [entry.name for entry in listed.crafts] == ["alpha-helper", "retry-helper"]
    assert index_reads


def test_an_old_catalog_rebuilds_names_from_the_default_revisions(tmp_path: Path) -> None:
    """A legacy store-local name cannot survive as the name in a fresh listing."""
    uri = _published(tmp_path)
    operations = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    operations.list_crafts(CraftListRequest(uri.store))
    path = tmp_path / CATALOG
    old = json.loads(path.read_bytes())
    for entry in old["crafts"].values():
        entry.pop("default_revision_name")
        entry["name"] = "store-local-label"
    path.write_text(json.dumps(old))

    result = BackendFactory().file(roots=(tmp_path,)).operations.list_crafts(CraftListRequest(uri.store))
    assert [entry.name for entry in result.crafts] == ["alpha-helper", "retry-helper"]


def test_a_read_only_registration_never_writes_the_store(tmp_path: Path) -> None:
    """Without a writer identity, the rebuilt catalog stays in memory."""
    uri = _published(tmp_path)
    BackendFactory().file(roots=(tmp_path,)).operations.list_crafts(CraftListRequest(uri.store))
    assert not (tmp_path / CATALOG).exists()


def test_a_write_removes_the_persisted_catalog(tmp_path: Path) -> None:
    """Publishing invalidates the catalog, and the next listing includes the new Craft."""
    uri = _published(tmp_path)
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    writer.operations.list_crafts(CraftListRequest(uri.store))
    index = writer.operations.fetch(uri).index
    writer.operations.update(uri, bundle("beta-helper", ID, prior=bundle("retry-helper", ID)), index.digest)
    assert not (tmp_path / CATALOG).exists()
    listed = writer.operations.list_crafts(CraftListRequest(uri.store))
    assert [entry.name for entry in listed.crafts] == ["alpha-helper", "beta-helper"]


def test_removing_a_craft_outside_the_backend_invalidates_a_warm_catalog(tmp_path: Path) -> None:
    """Fresh listing and metadata search validate membership against the file store."""
    uri = _published(tmp_path)
    writer = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI).operations
    writer.list_crafts(CraftListRequest(uri.store))
    operations = BackendFactory().file(roots=(tmp_path,)).operations
    assert {entry.uri.id for entry in operations.list_crafts(CraftListRequest(uri.store)).crafts} == {ID, OTHER_ID}

    shutil.rmtree(tmp_path / ".csp_store" / "crafts" / ID)

    listed = operations.list_crafts(CraftListRequest(uri.store))
    assert [entry.uri.id for entry in listed.crafts] == [OTHER_ID]
    found = operations.search(SearchRequest(stores=(uri.store,), query=SearchQuery("retry")))
    assert [hit.craft.uri.id for hit in found.hits] == [OTHER_ID]
