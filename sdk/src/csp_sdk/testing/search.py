"""Optional Craft and store search contracts for caller-controlled fixtures."""

from csp_sdk.backend import (
    Backend,
    LifecycleChange,
    ResultLimit,
    SearchQuery,
    SearchRequest,
    SearchResult,
    StoreSearchHit,
    StoreSearchRequest,
)
from csp_sdk.backend.validation import validate_search_result, validate_store_search
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.identity import new_craft_id
from csp_sdk.testing.concurrency import FilesFactory
from csp_sdk.testing.reads import require


def check_search(backend: Backend, request: SearchRequest, expected: tuple[CraftUri, ...]) -> SearchResult:
    """Validate search and require the fixture's exact ordered Craft identities."""
    if backend.operations.search is None:
        raise ValueError("check_search requires search")
    for store in request.stores or ():
        backend.addressing.validate_store(store)
    result = validate_search_result(request, backend.operations.search(request), addressing=backend.addressing)
    require(tuple(hit.craft.uri for hit in result.hits) == expected, "search differs from expected fixture identities")
    return result


def check_store_search(
    backend: Backend, request: StoreSearchRequest, expected: tuple[StoreUri, ...]
) -> tuple[StoreSearchHit, ...]:
    """Validate store search and require the fixture's exact ordered store locations."""
    if backend.operations.search_stores is None:
        raise ValueError("check_store_search requires search_stores")
    stores = validate_store_search(request, backend.operations.search_stores(request), addressing=backend.addressing)
    require(tuple(hit.store_uri for hit in stores) == expected, "store search differs from expected fixture locations")
    return stores


def check_search_ordering(backend: Backend, store: StoreUri, make: FilesFactory) -> None:
    """Require coverage and exact-name selection before result limits.

    The names `rank-term`, `rank-term-coverage` and `rank-term-coverage-example` must
    be unused in `store`, and other Crafts must not match `rank-term` or `coverage`.
    """
    publish = backend.operations.publish
    if publish is None or backend.operations.search is None:
        raise ValueError("check_search_ordering requires publish and search")
    partial, prefix, exact = (CraftUri(store, identity) for identity in sorted(new_craft_id() for _ in range(3)))
    for craft, name in (
        (partial, "rank-term"),
        (prefix, "rank-term-coverage-example"),
        (exact, "rank-term-coverage"),
    ):
        publish(craft, make(name, craft.id, None))
    request = SearchRequest(stores=(store,), query=SearchQuery("rank-term coverage"))
    check_search(backend, request, (prefix, exact, partial))
    bounded = check_search(backend, SearchRequest(stores=(store,), query=request.query, limit=1), (prefix,))
    require(bounded.skipped == (ResultLimit(),), "bounded search omitted its result-limit marker")
    check_search(backend, SearchRequest(stores=(store,), query=SearchQuery("rank-term-coverage")), (exact, prefix))


def check_search_follows_changes(writer: Backend, searcher: Backend, store: StoreUri, make: FilesFactory) -> None:
    """Require successful publication and lifecycle changes to appear in Search immediately.

    `make(name, id, prior)` builds a valid revision, extending `prior` when supplied. The names `fresh-*` must be
    unused in `store`, and no other Craft there may match the query `fresh`.
    """
    search = searcher.operations.search
    publish = writer.operations.publish
    if search is None or publish is None:
        raise ValueError("check_search_follows_changes requires search and publish")

    def find(text: str, expected: tuple[CraftUri, ...]) -> SearchResult:
        request = SearchRequest(stores=(store,), query=SearchQuery(text), target="metadata")
        return check_search(searcher, request, expected)

    craft = CraftUri(store, new_craft_id())
    first = make("fresh-alpha", craft.id, None)
    published = publish(craft, first)
    hit = find("fresh-alpha", (craft,)).hits[0]
    require(hit.craft.default_revision_digest == published.revision, "search lists a different default revision")
    other = CraftUri(store, new_craft_id())
    publish(other, make("fresh-beta", other.id, None))
    find("fresh", tuple(sorted((craft, other), key=str)))
    if writer.operations.update is not None:
        updated = writer.operations.update(craft, make("fresh-gamma", craft.id, first), published.index.digest)
        require(
            find("fresh-gamma", (craft,)).hits[0].craft.default_revision_digest == updated.revision, "stale revision"
        )
        find("fresh-alpha", ())
        published = updated
    if writer.operations.deprecate is not None:
        state = LifecycleChange("Retired")
        deprecated = writer.operations.deprecate(craft, state, published.index.digest)
        find("fresh", (other, craft))
        published = deprecated
    if writer.operations.revoke is not None:
        revoked = CraftUri(store, craft.id, published.index.default_revision_digest)
        writer.operations.revoke(revoked, LifecycleChange("Withdrawn"), published.index.digest)
        find("fresh", (other,))
