"""Snapshot-bound content search with bounded results and explicit coverage."""

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace

from csp_sdk.backend import SearchFailure, SearchRequest, SearchResult
from csp_sdk.backend.search import SearchAccumulator
from csp_sdk.errors import InvalidStoredDataError, OperationError
from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from csp_sdk.toolbox.literal_search import LiteralSearch, PreparedContent

from csp_backend_github.repository import Snapshot
from csp_backend_github.store_reader import StoreReader


class GitHubContentSearch:
    """Read each store at one commit; retain failures without exposing inaccessible content."""

    def __init__(
        self,
        reader: StoreReader,
        store_uris: Callable[[], tuple[StoreUri, ...]],
    ) -> None:
        self.reader, self.store_uris = reader, store_uris

    def search(self, request: SearchRequest) -> SearchResult:
        """Search the complete selected scope even when the result bound is reached.

        Results use canonical addresses. Failures may name the supplied address.
        """
        scope: dict[StoreUri, StoreUri] | None = None
        if request.stores is not None:
            scope = {}
            for store in request.stores:
                scope.setdefault(self.reader.repository.canonical(store), store)
        with self.reader.repository.api.read_scope():
            return self._search(request, scope)

    def _search(self, request: SearchRequest, scope: dict[StoreUri, StoreUri] | None) -> SearchResult:
        try:
            stores = scope if scope is not None else {store: store for store in self.store_uris()}
        except OperationError as exc:
            return SearchResult(errors=(SearchFailure.from_error(exc).backend_wide(),))
        results = SearchAccumulator(request.limit, query=request.query)
        errors: list[SearchFailure] = []
        matcher = LiteralSearch(request)
        heads: dict[StoreUri, str] = {}
        for store, requested_store in stores.items():
            try:
                storage = self.reader.repository.snapshots
                with storage.batch() if storage is not None else nullcontext():
                    snapshot, catalog = self.reader.search_catalog(store)
                    if request.query is not None and request.target != "metadata":
                        snapshot = self.reader.repository.publication_snapshot(snapshot)
                    fragment = self._scan(snapshot, matcher, catalog)
                results.merge(fragment)
                heads[snapshot.store] = snapshot.head
            except (CspError, OperationError) as exc:
                errors.append(SearchFailure.from_error(exc, requested_store))
        result = results.result(tuple(errors))
        return replace(
            result,
            hits=tuple(
                replace(
                    hit,
                    browser_url=self.reader.revision_url(
                        heads[hit.craft.uri.store], hit.craft.uri, hit.craft.default_revision_digest
                    ),
                )
                for hit in result.hits
            ),
        )

    def _scan(self, snapshot: Snapshot, matcher: LiteralSearch, catalog: tuple[SearchEntry, ...]) -> SearchAccumulator:
        def content(entry: SearchEntry) -> PreparedContent:
            index = self.reader.index(snapshot, entry.uri.id)
            if index is None:
                raise InvalidStoredDataError("catalog references an unpublished Craft")
            return self.reader.content(snapshot, index, entry.default_revision_digest)

        return matcher.scan_entries(catalog, content)
