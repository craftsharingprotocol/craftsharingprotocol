"""Combined search ordering and atomic store contributions."""

import pytest
from csp_sdk.backend import LifecycleChange
from csp_sdk.backend.search import ResultLimit, SearchQuery, SearchRequest
from csp_sdk.errors import InvalidStoredDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, revision_files, seed

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.content_search import GitHubContentSearch
from csp_backend_github.repository import Repository
from csp_backend_github.store_reader import StoreReader


def test_global_limit_orders_active_crafts_across_stores(setup_backend: BackendSetup) -> None:
    """The combined limit applies after lifecycle ordering across the complete scope."""
    api, backend = setup_backend
    seed(api, "bob/store")
    bob = StoreUri("csp+https://github.com/bob/store")
    published = backend.operations.publish(URI, revision_files())
    backend.operations.deprecate(URI, LifecycleChange("Superseded"), published.index.digest)
    active = CraftUri(STORE, OTHER_ID)
    backend.operations.publish(active, revision_files("other", OTHER_ID))
    backend.operations.publish(CraftUri(bob, ID), revision_files())
    backend.operations.publish(CraftUri(bob, OTHER_ID), revision_files("other", OTHER_ID))
    assert backend.operations.search is not None
    result = backend.operations.search(SearchRequest(stores=(bob, STORE), limit=2))
    assert [found.craft.uri for found in result.hits] == [active, CraftUri(bob, OTHER_ID)]
    assert result.skipped == (ResultLimit(),)
    assert not result.errors


def test_failed_store_discards_hits_omissions_and_local_overflow(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A content failure discards the whole store contribution, including its limit marker."""
    api, backend = setup_backend
    seed(api, "bob/store")
    bob = StoreUri("csp+https://github.com/bob/store")
    backend.operations.publish(URI, revision_files(extra=File("references/invalid.txt", b"\xff")))
    backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))
    backend.operations.publish(CraftUri(bob, ID), revision_files())
    repository = Repository(api, GitHubAddressing("github.com"))
    reader = StoreReader(repository)
    operation = GitHubContentSearch(reader, lambda: (STORE, bob))
    read = reader.content
    reads = []

    def change(*args: object, **kwargs: object) -> object:
        if args[0].store == STORE:
            if reads:
                raise InvalidStoredDataError("invalid revision")
            reads.append(1)
        return read(*args, **kwargs)

    monkeypatch.setattr(reader, "content", change)
    result = operation.search(SearchRequest(query=SearchQuery("Bound"), limit=1, target="all"))
    assert [found.craft.uri for found in result.hits] == [CraftUri(bob, ID)]
    assert not result.skipped
    assert len(result.errors) == 1
    assert result.errors[0].store == STORE
    assert result.errors[0].code == "InvalidStoredData"
