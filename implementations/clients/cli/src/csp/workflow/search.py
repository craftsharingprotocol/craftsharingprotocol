"""Search workspace sources with local discovery declines."""

from collections.abc import Sequence
from dataclasses import dataclass

import yaml
from csp_sdk.model.identity import StoreUri, UserUri

from csp.formats.servers import ServerDef
from csp.workspace import Workspace
from csp.workspace.store_registry import resolve_store_uri


@dataclass(frozen=True)
class SearchInputs:
    servers: dict[str, ServerDef]
    store_uris: tuple[StoreUri, ...]
    declined: frozenset[str]
    store_users: dict[StoreUri, UserUri]


def prepare_search(ws: Workspace, stores: Sequence[str] = ()) -> SearchInputs:
    """Load explicit stores or configured sources, their servers, and search declines."""
    try:
        entries = ws.vault.stores_fs_provider().registrations()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise RuntimeError(f"Could not load sources: {exc}") from exc
    store_uris = (
        tuple(dict.fromkeys(resolve_store_uri(value, entries) for value in stores))
        if stores
        else tuple(entry.uri for entry in entries if entry.source)
    )
    servers = ws.rpc_servers(drafts=any(ws.is_draft_store(uri) for uri in store_uris))
    try:
        declined = frozenset(record.target for record in ws.vault.declines_fs_provider().list("search"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise RuntimeError(f"Could not load search declines: {exc}") from exc
    return SearchInputs(servers, store_uris, declined, ws.identity.store_users(*store_uris))
