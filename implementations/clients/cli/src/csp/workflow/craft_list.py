"""List one store's craft catalog through the backend registered for it."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from csp_sdk.backend.listing import DEFAULT_LIST_LIMIT

from csp.workspace.backend_connection import connect_store

if TYPE_CHECKING:
    from csp_sdk.backend import CraftListEntry
    from csp_sdk.model.identity import StoreUri

    from csp.workspace import Workspace


@dataclass(frozen=True)
class CraftListing:
    """Craft entries in name order and the next cursor, if any."""

    store_uri: StoreUri
    crafts: tuple[CraftListEntry, ...]
    next_cursor: str | None = None

    def document(self) -> dict:
        """Return the listing for JSON output."""
        result: dict = {
            "store_uri": str(self.store_uri),
            "crafts": [entry.document() for entry in self.crafts],
        }
        if self.next_cursor is not None:
            result["next_cursor"] = self.next_cursor
        return result


def list_crafts(
    ws: Workspace,
    store: str,
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
    all_pages: bool = False,
) -> CraftListing:
    """Return one page or follow every cursor using the requested page size."""
    from csp_sdk.backend import CraftListRequest
    from csp_sdk.errors import InvalidParameterError, MissingRequiredMethodError

    from csp.workspace.store_registry import resolve_store_uri

    if all_pages and cursor is not None:
        raise InvalidParameterError("listing every craft takes no cursor")
    uri = resolve_store_uri(store, ws.vault.stores_fs_provider().registrations())
    request = CraftListRequest(uri, cursor, limit)
    with connect_store(ws, uri) as client:
        if client.lister is None:
            raise MissingRequiredMethodError("server does not advertise crafts/list")
        if client.store_resolver is not None:
            uri = client.store_resolver.canonical_store(uri)
            request = replace(request, store=uri)
        if all_pages:
            return CraftListing(uri, tuple(client.lister.iterate(uri, limit=request.limit)))
        page = client.lister.list(request)
        return CraftListing(uri, page.crafts, page.next_cursor)
