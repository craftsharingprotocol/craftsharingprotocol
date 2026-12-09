"""Page one store's verified catalog, decoding it once per catalog version."""

from contextlib import nullcontext
from typing import TYPE_CHECKING

from csp_sdk.backend import CraftListPage, CraftListRequest, stored_data
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.toolbox.listing import CatalogIndex, CatalogPager

from csp_backend_github.store_reader import StoreReader

if TYPE_CHECKING:
    from csp_sdk.model.identity import StoreUri


class GitHubListing:
    """List Crafts from the catalog projection search reads, with one freshness check per fresh request."""

    def __init__(self, reader: StoreReader, pager: CatalogPager | None = None) -> None:
        self.reader = reader
        self.pager = pager if pager is not None else CatalogPager()
        self._indexed: set[StoreUri] = set()

    def list_crafts(self, request: CraftListRequest) -> CraftListPage:
        """Return one name-ordered page that names each Craft in the caller's store spelling."""
        repository = self.reader.repository
        continuing = repository.recent_reads() if request.cursor is not None else nullcontext()
        with stored_data(), repository.api.read_scope(), repository.file_scope(), continuing:
            return self.pager.page(request, lambda: self._catalog(request))

    def _catalog(self, request: CraftListRequest) -> CatalogIndex:
        repository = self.reader.repository
        store = repository.canonical(request.store)
        storage = repository.snapshots
        with storage.batch() if storage is not None else nullcontext():
            if request.store in self._indexed:
                version = self.reader.catalog_version(repository.fresh_snapshot(store))
                if (cached := self.pager.cached(request.store, version)) is not None:
                    return cached
            snapshot, catalog = self.reader.search_catalog(store)
            entries = tuple(
                cached
                if request.store == snapshot.store
                else parse_summary(
                    dump({**load(cached.raw, "catalog entry"), "uri": f"{request.store}#{cached.uri.id}"})
                )
                for cached in catalog
            )
        self._indexed.add(request.store)
        head = snapshot.head
        return self.pager.index(
            request.store,
            self.reader.catalog_version(snapshot),
            lambda: entries,
            browser_url=lambda entry: self.reader.revision_url(head, entry.uri, entry.default_revision_digest),
        )
