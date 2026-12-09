"""Assemble a verified backend connection from workspace registrations."""

from collections.abc import Iterator
from contextlib import contextmanager

from csp_sdk.client import Client
from csp_sdk.errors import InvalidParameterError, MissingRequiredMethodError, UnauthenticatedError
from csp_sdk.model import StoreUri, UserUri
from csp_sdk.model.identity import exact_store

from csp.formats.servers import ServerDef
from csp.store_uri import store_host
from csp.workspace import Workspace


@contextmanager
def connect_backends(
    ws: "Workspace", *, store: StoreUri | None = None, server: str | None = None, user_uri: UserUri | None = None
) -> Iterator[Client]:
    """Connect selected workspace registrations, routing a supplied store by URI.

    A server name restricts selection to that registration. With neither selector,
    the verified client composes every configured backend.
    """
    from csp_sdk.client.state import FileIndexState

    from csp.ops.backend_connection import connect_backends as connect_registered
    from csp.ops.backend_connection import serves_store

    servers = select_servers(ws, store=store, server=server)
    store_users = ws.identity.store_users(*((store,) if store is not None else ()))
    if store is not None and user_uri is not None:
        for name, entry in servers.items():
            if not serves_store(name, entry, store):
                continue
            key = exact_store(store)
            if entry.is_file and entry.command_account() is not None:
                store_users[key] = user_uri
            if entry.is_github and user_uri.host.lower() == store_host(store):
                if key in store_users:
                    store_users[key] = user_uri
                else:
                    servers[name] = entry.model_copy(update={"user_uri": user_uri})
    state = FileIndexState(ws.fetched_fs_provider().directory / "index")
    with connect_registered(
        servers,
        state,
        stores=(store,) if store is not None else None,
        trusted_stores=trusted_stores(ws),
        store_users=store_users,
    ) as client:
        yield client


def trusted_stores(ws: "Workspace") -> tuple[StoreUri, ...]:
    """Return the stores the user explicitly trusts for source traversal."""
    return tuple(entry.uri for entry in ws.vault.stores_fs_provider().registrations() if entry.trusted)


@contextmanager
def connect_store(ws: "Workspace", store: StoreUri, *, user_uri: str | None = None) -> Iterator[Client]:
    """Connect the workspace's verified client to the one registration serving this store."""
    with connect_backends(ws, store=store, user_uri=UserUri(user_uri) if user_uri is not None else None) as client:
        yield client


def store_actor(client: Client, store: StoreUri, *, configured: UserUri | None) -> UserUri:
    """Resolve the acting account, using explicit configuration for backends without whoami."""
    try:
        actor = client.whoami(store)
    except MissingRequiredMethodError:
        if configured is None:
            raise
        return configured
    if actor is None:
        raise UnauthenticatedError(f"The backend has no acting identity for {store}.")
    return actor


def select_servers(
    ws: "Workspace", *, store: StoreUri | None = None, server: str | None = None
) -> dict[str, ServerDef]:
    """Load trusted registrations and honor an explicit backend selection."""
    servers = ws.rpc_servers(drafts=store is not None and ws.is_draft_store(store))
    if server is None:
        return servers
    from csp.ops.backend_connection import server_scopes

    server_scopes(servers)
    entry = servers.get(server)
    if entry is None:
        raise InvalidParameterError(f"server {server!r} is not configured in {ws.servers_fs_provider().path}")
    return {server: entry}
