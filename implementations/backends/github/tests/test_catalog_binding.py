"""Search rejects metadata from a different revision of the same Craft."""

from dataclasses import replace

import pytest
from csp_sdk.backend import SearchQuery, SearchRequest
from csp_sdk.model import CraftIndex
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import VerifiedCraftMetadata
from helpers import ID, OTHER_ID, STORE, URI, ConsumerSetup, capability, revision_files, seed

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.repository import Repository, Snapshot
from csp_backend_github.store_reader import StoreReader


@pytest.mark.parametrize(
    "search_request",
    [
        SearchRequest(),
        SearchRequest(query=SearchQuery("Bound"), target="metadata"),
        SearchRequest(query=SearchQuery("Bound")),
    ],
    ids=["browse", "metadata", "content"],
)
def test_search_rejects_stale_metadata_from_same_craft(
    consumer: ConsumerSetup, monkeypatch: pytest.MonkeyPatch, search_request: SearchRequest
) -> None:
    """Discard a stale store's complete contribution while retaining other stores."""
    api, backend, target = consumer
    backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other-craft", OTHER_ID))
    original = revision_files()
    first = backend.operations.publish(URI, original)
    reader = StoreReader(Repository(api, GitHubAddressing("github.com")))
    stale = reader.metadata(reader.snapshot(STORE), first.index)
    updated = backend.operations.update(URI, revision_files("new-name", prior=original), first.index.digest)
    assert stale.digest != updated.revision
    healthy_store = StoreUri("csp+https://github.com/bob/store")
    seed(api, "bob/store")
    healthy_uri = CraftUri(healthy_store, OTHER_ID)
    backend.operations.publish(healthy_uri, revision_files("healthy-craft", OTHER_ID))
    api.commits[api.repos["alice/store"]["head"]]["message"] = "External commit"
    current_metadata = StoreReader.metadata

    def cached_metadata(self: StoreReader, snapshot: Snapshot, index: CraftIndex) -> VerifiedCraftMetadata:
        return stale if snapshot.store == STORE and index.id == ID else current_metadata(self, snapshot, index)

    monkeypatch.setattr(StoreReader, "metadata", cached_metadata)
    result = capability(target, "search").search(replace(search_request, stores=(STORE, healthy_store)))

    assert [hit.craft.uri for hit in result.hits] == [healthy_uri]
    assert len(result.errors) == 1
    assert result.errors[0].store == STORE
    assert result.errors[0].code == "InvalidStoredData"
