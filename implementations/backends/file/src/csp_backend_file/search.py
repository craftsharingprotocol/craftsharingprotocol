"""Bounded literal search over explicitly registered and verified filesystem stores."""

from collections.abc import Callable
from dataclasses import replace

from csp_sdk.backend import CraftListPage, CraftListRequest, SearchFailure, SearchRequest, SearchResult
from csp_sdk.backend.search import SearchAccumulator
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftIndex
from csp_sdk.model.catalog import SearchEntry, parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import VerifiedCraftMetadata, catalog_entry
from csp_sdk.toolbox.cache import ProjectionCache
from csp_sdk.toolbox.file_store import FileStoreReader, revision_root
from csp_sdk.toolbox.listing import CatalogPager
from csp_sdk.toolbox.literal_search import LiteralSearch, PreparedContent

from csp_backend_file.catalog import FileCatalogs
from csp_backend_file.filesystem import FileStores, StoreFiles
from csp_backend_file.reading import reader, revision_browser_url


def _no_content(_entry: SearchEntry) -> PreparedContent:
    raise AssertionError("metadata search reads no revision content")


class FileSearch:
    """Search only trusted local registrations and retain per-store failures."""

    def __init__(
        self,
        stores: FileStores,
        store_uris: Callable[[], tuple[StoreUri, ...]],
        metadata: ProjectionCache[VerifiedCraftMetadata],
        content: ProjectionCache[PreparedContent],
        *,
        writable: bool = False,
    ) -> None:
        self.pager = CatalogPager()
        self.catalogs = FileCatalogs(stores, self._catalog_metadata, self.pager, writable=writable)
        self.stores = stores
        self.store_uris = store_uris
        self.metadata = metadata
        self.content = content

    @staticmethod
    def _key(files: StoreFiles, source: FileStoreReader, index: CraftIndex) -> str:
        prefix = revision_root(index.id, index.default_revision_digest)
        signature = files.signature(source.entries_for(prefix))
        return f"{source.store}#{index.id}@{index.default_revision_digest}:{signature}"

    def _metadata(self, source: FileStoreReader, index: CraftIndex, key: str) -> VerifiedCraftMetadata:
        def build() -> tuple[VerifiedCraftMetadata, int]:
            metadata = source.metadata(index)
            return metadata, len(metadata.metadata.raw) * 4 + len(key) + 256

        return self.metadata.memoize(key, build)

    def _content(self, source: FileStoreReader, index: CraftIndex, key: str) -> PreparedContent:
        def build() -> tuple[PreparedContent, int]:
            content = source.search_content(index, index.default_revision_digest)
            size = sum(
                256 + sum((len(line) + len(folded)) * 4 for line, folded in zip(file.lines, file.folded, strict=True))
                for file in content.files
            )
            return content, size + len(key)

        return self.content.memoize(key, build)

    def list_crafts(self, request: CraftListRequest) -> CraftListPage:
        """Page one store's catalog in name order, read from its persisted projection when current."""
        self.stores.addressing.validate_store(request.store)
        return self.pager.page(request, lambda: self.catalogs.index(request.store))

    def _catalog_metadata(self, files: StoreFiles, source: FileStoreReader, index: CraftIndex) -> VerifiedCraftMetadata:
        return self._metadata(source, index, self._key(files, source, index))

    def search(self, request: SearchRequest) -> SearchResult:
        """Verify each store before merging its matching summaries and evidence."""
        stores = request.stores if request.stores is not None else self.store_uris()
        for store in stores:
            self.stores.addressing.validate_store(store)
        search = LiteralSearch(request)
        accumulated = SearchAccumulator(
            request.limit, query=request.query, store_identity=self.stores.addressing.store_identity
        )
        errors = []
        for store in stores:
            try:
                if request.query is None or request.target == "metadata":
                    catalog = self.catalogs.index(store)
                    entries = catalog.entries
                    if request.craft_id is not None:
                        position = catalog.positions.get(request.craft_id)
                        entries = () if position is None else (entries[position],)
                    accumulated.merge(
                        search.scan_entries(
                            entries,
                            _no_content,
                            store_identity=self.stores.addressing.store_identity,
                        )
                    )
                    continue
                with self.stores.open(store) as files:
                    source = reader(files, store)
                    source.store_metadata()
                    indices = source.indices()
                    if request.craft_id is not None:
                        index = indices.get(request.craft_id)
                        indices = {} if index is None else {index.id: index}
                    keys = {identity: self._key(files, source, index) for identity, index in indices.items()}
                    summaries = (
                        parse_summary(
                            dump(catalog_entry(str(store), index, self._metadata(source, index, keys[index.id])))
                        )
                        for index in indices.values()
                    )
                    scoped = search.scan_entries(
                        summaries,
                        lambda entry, source=source, indices=indices, keys=keys: self._content(
                            source, indices[entry.uri.id], keys[entry.uri.id]
                        ),
                        store_identity=self.stores.addressing.store_identity,
                    )
                with self.stores.open(store):
                    pass
                accumulated.merge(scoped)
            except (CspError, OperationError) as exc:
                errors.append(SearchFailure.from_error(exc, store))
        result = accumulated.result(tuple(errors))
        return replace(
            result,
            hits=tuple(
                replace(
                    hit, browser_url=revision_browser_url(self.stores, hit.craft.uri, hit.craft.default_revision_digest)
                )
                for hit in result.hits
            ),
        )
