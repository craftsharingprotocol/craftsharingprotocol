"""Connect to backend commands selected by trusted local registrations."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from csp_sdk.backend import UriPrefixAddressing
from csp_sdk.backend.addressing import scope_mismatch, validate_connection_scopes
from csp_sdk.client import Client, IndexState, StdioRegistration, connect_stdio
from csp_sdk.client.downloads import FileDownloader
from csp_sdk.errors import ErrorReason, InvalidParameterError, OperationError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri, UserUri

from csp.formats.servers import ServerDef, StdioServerDef
from csp.store_uri import store_host


def server_addressing(name: str, entry: ServerDef) -> UriPrefixAddressing:
    """Build literal client routing from trusted registration prefixes."""
    try:
        return UriPrefixAddressing(*entry.uri_prefixes)
    except (CspError, TypeError, ValueError) as exc:
        raise ValueError(f"servers.yml entry {name!r}: {exc}") from exc


def server_scopes(servers: Mapping[str, ServerDef]) -> dict[str, UriPrefixAddressing]:
    """Build and validate the trusted scopes before selecting any server."""
    try:
        scopes = {name: server_addressing(name, entry) for name, entry in servers.items()}
        if scopes:
            validate_connection_scopes(scopes, addressing=lambda policy: policy)
    except ValueError as exc:
        raise InvalidParameterError(str(exc)) from exc
    return scopes


def serves_store(name: str, entry: ServerDef, store: StoreUri) -> bool:
    """Match a resource against the registration's trusted URI prefixes."""
    if store.scheme not in entry.schemes:
        return False
    try:
        server_addressing(name, entry).validate_store(store)
    except OperationError as exc:
        if exc.reason != ErrorReason.BACKEND_SCOPE_MISMATCH:
            raise
        return False
    return True


def unserved_store(store: StoreUri | None, servers: Mapping[str, ServerDef]) -> OperationError:
    """Reject a store that no registration serves, with the step that would register a backend.

    ``csp servers add`` keeps one fixed entry per preset and refuses to replace it,
    so an existing preset needs its scope reviewed instead.
    """
    error = scope_mismatch()
    if store is None:
        return error
    if store.scheme == "csp+https":
        preset, host = "github", store_host(store)
        add = f"csp servers add github --host {host}"
        scope, argument = f"csp+https://{host}/", f"--host {host}"
        kind = "GitHub backend for this host"
    elif store.scheme == "csp+file":
        preset = "file"
        add = "csp servers add file --root <directory>"
        scope, argument = f"{store}/", "--root for this directory"
        kind = "file backend for this directory"
    else:
        return error
    if preset in servers:
        error.add_note(
            f"The {preset!r} registration does not cover this store, and csp servers add will not replace it. "
            f"Review that entry in servers.yml: add {scope} to uri_prefixes and {argument} to command."
        )
    else:
        error.add_note(f"Register a {kind}: {add}")
    return error


def _backend_command(entry: StdioServerDef, user_uri: UserUri | None) -> tuple[str, ...]:
    command = tuple(entry.command)
    account = user_uri or entry.user_uri
    if entry.is_file and user_uri is not None:
        return tuple(entry.file_command(user_uri))
    if entry.is_github and account is not None:
        return (*command, "--user-uri", str(account))
    return command


@contextmanager
def connect_backends(
    servers: Mapping[str, ServerDef],
    state: IndexState,
    *,
    stores: Sequence[StoreUri] | None = None,
    timeout: float = 30.0,
    trusted_stores: Sequence[StoreUri] = (),
    store_users: Mapping[StoreUri, UserUri] | None = None,
) -> Iterator[Client]:
    """Translate workspace selections and compose verified SDK connections."""
    try:
        if not servers:
            raise unserved_store(stores[0] if stores else None, servers)
        scopes = server_scopes(servers)
        if stores is not None:
            for store in stores:
                if not any(serves_store(name, entry, store) for name, entry in servers.items()):
                    raise unserved_store(store, servers)
            servers = {
                name: entry
                for name, entry in servers.items()
                if any(serves_store(name, entry, store) for store in stores)
            }
            if not servers:
                raise ValueError("at least one store is required")
        registrations = {}
        store_commands = {}
        downloads = {}
        for name, entry in servers.items():
            if not isinstance(entry, StdioServerDef):
                raise TypeError(f"servers.yml entry {name!r} has an unknown transport")
            registrations[name] = StdioRegistration(addressing=scopes[name], command=_backend_command(entry, None))
            if entry.is_github or (entry.is_file and entry.command_account() is not None):
                for store, user_uri in (store_users or {}).items():
                    if serves_store(name, entry, store):
                        if entry.is_github and user_uri.host.lower() != store_host(store):
                            raise ValueError(f"user_uri for {store} must name its GitHub host")
                        store_commands[store] = _backend_command(entry, user_uri)
            if entry.download_origins or entry.download_roots:
                try:
                    downloader = FileDownloader(
                        tuple(entry.download_origins or ()),
                        roots=tuple(Path(root) for root in entry.download_roots or ()),
                    )
                except (OSError, ValueError) as exc:
                    raise ValueError(f"servers.yml entry {name!r}: {exc}") from exc
                if all(
                    store.scheme != "csp+file" or downloader.covers_local_store(store)
                    for store in stores or ()
                    if serves_store(name, entry, store)
                ):
                    downloads[name] = downloader
    except ValueError as exc:
        raise InvalidParameterError(str(exc)) from exc
    timeouts = {name: entry.timeout for name, entry in servers.items() if entry.timeout is not None}
    with connect_stdio(
        registrations,
        state,
        timeout=timeout,
        timeouts=timeouts,
        trusted_stores=trusted_stores,
        download=downloads,
        store_commands=store_commands,
        initial_stores=stores or (),
    ) as client:
        yield client
