"""Store discovery through the registered backends."""

from typing import TYPE_CHECKING

from csp_sdk.backend import StoreSearchHit, StoreSearchQuery, StoreSearchRequest
from csp_sdk.backend.addressing import accepts_prefix, scope_mismatch
from csp_sdk.client import MemoryIndexState
from csp_sdk.errors import ErrorReason, MissingRequiredMethodError, OperationError
from csp_sdk.model import StoreUri
from csp_sdk.model.identity import exact_store

from csp.ops.backend_connection import connect_backends, server_scopes
from csp.workspace.backend_connection import select_servers

if TYPE_CHECKING:
    from csp.workspace import Workspace


def search_stores(
    ws: "Workspace",
    query: str | None = None,
    *,
    store_uri_prefix: str | None = None,
    limit: int = 100,
    server: str | None = None,
) -> tuple[StoreSearchHit, ...]:
    """Collect each backend's bounded candidates without a global URI-ordered cap.

    Failures propagate because store search has no partial-error result shape.
    """
    request = StoreSearchRequest(
        query=StoreSearchQuery(query) if query is not None else None,
        store_uri_prefix=store_uri_prefix,
        limit=limit,
    )
    servers = select_servers(ws, server=server)
    if not servers:
        raise scope_mismatch()
    addressing = server_scopes(servers)
    state = MemoryIndexState()
    candidates: dict[StoreUri, StoreSearchHit] = {}
    answered = False
    for name, entry in servers.items():
        policy = addressing[name]
        if request.store_uri_prefix is not None:
            prefix = request.store_uri_prefix
            if not accepts_prefix(policy, request.store_uri_prefix) or not any(
                str(scope).startswith(prefix) or (not isinstance(scope, StoreUri) and prefix.startswith(str(scope)))
                for scope in policy.scope
            ):
                continue
        try:
            with connect_backends({name: entry}, state) as client:
                if client.store_search is None:
                    if server is not None or request.store_uri_prefix is not None:
                        raise MissingRequiredMethodError("server does not advertise stores/search")
                    continue
                hits = client.store_search.search(
                    query=request.query, store_uri_prefix=request.store_uri_prefix, limit=request.limit
                )
        except OperationError as exc:
            if request.store_uri_prefix is None or exc.reason != ErrorReason.BACKEND_SCOPE_MISMATCH:
                raise
            continue
        answered = True
        for hit in hits:
            candidates.setdefault(exact_store(hit.store_uri), hit)
    if not answered:
        if request.store_uri_prefix is not None:
            raise scope_mismatch()
        raise MissingRequiredMethodError("server does not advertise stores/search")
    return tuple(candidates.values())
