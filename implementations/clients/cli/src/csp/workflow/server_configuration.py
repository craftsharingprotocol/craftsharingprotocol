"""Backend registration removal."""

from collections.abc import Callable, Iterable

from csp_sdk.model.identity import StoreUri

from csp.formats.store import StoreRegistration
from csp.ops.backend_connection import serves_store
from csp.workspace.providers.servers_fs import ServersFileSystemProvider


def remove_server(
    provider: ServersFileSystemProvider,
    name: str,
    stores: Callable[[], Iterable[StoreRegistration]],
    *,
    is_draft_store: Callable[[StoreUri], bool],
    force: bool = False,
) -> None:
    """Delete a backend registration, unless an active store would lose its backend.

    Registrations route by disjoint URI prefixes, so only this entry can serve its stores. The draft store is exempt:
    the CLI starts the file backend for it when no entry does. With *force*, stores.yml is not read.
    """
    entry = provider.load().servers.get(name)
    if entry is None:
        raise ValueError(f"Unknown server {name!r}")
    if not force:
        orphaned = [
            str(store.uri)
            for store in stores()
            if (store.source or store.destination)
            and serves_store(name, entry, store.uri)
            and not is_draft_store(store.uri)
        ]
        if orphaned:
            raise ValueError(
                f"Server {name!r} is the only backend for: {', '.join(orphaned)}. "
                "Run `csp store sources remove` or `csp store destinations remove` for those stores first, "
                "or pass --force to remove the server anyway."
            )
    provider.remove(name)
