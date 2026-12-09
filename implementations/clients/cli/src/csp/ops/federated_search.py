"""Federated search: query every RPC backend registered in servers.yml.

Each registered server answers the ``crafts/search`` method; HTTP servers are
called directly and stdio servers are launched per query.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from csp_sdk.errors import InvalidParameterError, MissingRequiredMethodError, OperationError, ProtocolError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import exact_store

from csp.ops.backend_connection import connect_backends, server_scopes, serves_store
from csp.ops.results import BackendFailure

if TYPE_CHECKING:
    from collections.abc import Mapping

    from csp_sdk.backend import SearchResult
    from csp_sdk.backend.search import ResultLimit, SearchHit, SkippedContent
    from csp_sdk.model.identity import StoreUri, UserUri

    from csp.formats.servers import ServerDef

SERVER_TIMEOUT = 30.0


@dataclass(frozen=True)
class FederatedHit:
    """One search hit attributed to the server that returned it."""

    server: str
    hit: "SearchHit"


@dataclass(frozen=True)
class FederatedSkip:
    """Content or results a server declined to return."""

    server: str
    detail: "SkippedContent | ResultLimit"


@dataclass
class FederatedSearchReport:
    """Aggregated cross-server search outcome."""

    pattern: str | None
    hits: list[FederatedHit] = field(default_factory=list)
    errors: list[BackendFailure] = field(default_factory=list)
    skipped: list[FederatedSkip] = field(default_factory=list)
    craft_id: str | None = None

    @property
    def total_hits(self) -> int:
        return len(self.hits)


def federated_search(
    servers: "Mapping[str, ServerDef]",
    text: str | None = None,
    *,
    limit: int = 100,
    timeout: float = SERVER_TIMEOUT,
    store_uris: "tuple[StoreUri, ...] | None" = None,
    craft_id: str | None = None,
    include_content: bool = False,
    match: Literal["keywords", "phrase"] = "keywords",
    declined: frozenset[str] = frozenset(),
    store_users: "Mapping[StoreUri, UserUri] | None" = None,
) -> FederatedSearchReport:
    """Query each registered server's ``crafts/search`` and merge the results.

    Rank the combined candidates and apply one result limit after local declines.
    Retain backend errors and omissions alongside successful hits.
    """
    from csp_sdk.backend.search import ResultLimit, SearchQuery, SearchRequest, SkippedContent, search_order
    from csp_sdk.client.state import MemoryIndexState

    report = FederatedSearchReport(pattern=text, craft_id=craft_id)
    try:
        server_scopes(servers)
    except InvalidParameterError as exc:
        report.errors.append(BackendFailure("servers.yml", exc))
        return report
    state = MemoryIndexState()
    seen: set[tuple] = set()
    query = SearchQuery(text=text, match=match) if text is not None else None
    request = SearchRequest(
        query=query, limit=limit, target="all" if include_content else "metadata", craft_id=craft_id
    )
    for name, entry in servers.items():
        scoped = store_uris
        if store_uris is not None:
            scoped = tuple(s for s in store_uris if serves_store(name, entry, s))
            if not scoped:
                # None would mean unbounded; an empty explicit scope skips the server.
                continue
        try:
            with connect_backends(
                {name: entry}, state, stores=scoped, timeout=timeout, store_users=store_users
            ) as client:
                if client.search is None:
                    report.errors.append(
                        BackendFailure(name, MissingRequiredMethodError("server does not advertise crafts/search"))
                    )
                    continue
                result: SearchResult = client.search.search(replace(request, stores=scoped))
        except OperationError as exc:
            report.errors.append(BackendFailure(name, exc))
            continue
        except CspError as exc:
            error = ProtocolError("backend response failed validation")
            error.__cause__ = exc
            report.errors.append(BackendFailure(name, error))
            continue

        for hit in result.hits:
            uri = hit.craft.uri
            store = exact_store(uri.store)
            if uri.id in declined or hit.craft.default_revision_digest in declined:
                continue
            key = (store, uri.id, uri.digest, hit.craft.default_revision_digest)
            if key not in seen:
                seen.add(key)
                report.hits.append(FederatedHit(name, hit))
        for skipped in result.skipped:
            if isinstance(skipped, SkippedContent):
                uri = skipped.uri
                if uri.id in declined or uri.digest in declined:
                    continue
            report.skipped.append(FederatedSkip(name, skipped))
        for failure in result.errors:
            report.errors.append(BackendFailure(name, failure.error, failure.store))

    report.hits.sort(key=lambda candidate: search_order(candidate.hit, query=query))
    limited = {item.server for item in report.skipped if isinstance(item.detail, ResultLimit)}
    for candidate in report.hits[limit:]:
        if candidate.server not in limited:
            report.skipped.append(FederatedSkip(candidate.server, ResultLimit()))
            limited.add(candidate.server)
    del report.hits[limit:]
    return report
