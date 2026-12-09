"""Workspace source and destination membership changes."""

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from typing import Literal

from csp_sdk.client import Client
from csp_sdk.errors import MissingRequiredMethodError
from csp_sdk.model.identity import StoreUri

from csp.formats.store import StoreRegistration
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from csp.workspace.store_registry import resolve_store_uri

Membership = Literal["source", "destination"]
ConnectStore = Callable[[StoreUri], AbstractContextManager[Client]]


def find_store(
    entries: Sequence[StoreRegistration], target: str, connect: ConnectStore | None
) -> StoreRegistration | None:
    """Look up saved settings, resolving alternate spellings when needed."""
    uri = resolve_store_uri(target, entries)
    known = next((entry for entry in entries if entry.uri == uri), None)
    if known is not None or connect is None or not entries:
        return known
    with connect(uri) as client:
        if client.store_resolver is None:
            raise MissingRequiredMethodError("server does not advertise stores/resolve")
        canonical = client.store_resolver.resolve(uri).store_uri
    return next((entry for entry in entries if entry.uri == canonical), None)


def add_store(
    provider: StoresFileSystemProvider,
    target: str,
    membership: Membership | None,
    *,
    connect: ConnectStore,
    alias: str | None = None,
    trusted: bool = False,
) -> StoreRegistration:
    """Resolve backend access before saving local settings. Without a membership, only the entry is saved."""
    if membership not in {None, "source", "destination"} or trusted and membership != "source":
        raise ValueError("choose source or destination membership; only a source can be trusted")
    entries = provider.registrations()
    uri = resolve_store_uri(target, entries)
    with connect(uri) as client:
        if client.store_resolver is None:
            raise MissingRequiredMethodError("server does not advertise stores/resolve")
        canonical = client.store_resolver.resolve(uri).store_uri
    previous = next((entry for entry in entries if entry.uri == canonical), None)
    alternate = next((entry for entry in entries if entry.uri == uri and uri != canonical), None)
    previous = previous or alternate or StoreRegistration(canonical)
    selected = replace(
        previous,
        uri=canonical,
        alias=alias if alias is not None else previous.alias,
        source=previous.source or membership == "source",
        destination=previous.destination or membership == "destination",
        trusted=previous.trusted or trusted,
    )
    provider.configure(selected, resolved_from=uri)
    return selected


def remove_store(
    provider: StoresFileSystemProvider, target: str, membership: Membership, *, connect: ConnectStore | None = None
) -> StoreRegistration:
    """Withdraw one membership, clearing its trust or default selection."""
    if membership not in {"source", "destination"}:
        raise ValueError("choose source or destination membership")
    previous = find_store(provider.registrations(), target, connect)
    if previous is None or not getattr(previous, membership):
        raise ValueError(f"Unknown {membership} store {target!r}")
    selected = (
        replace(previous, source=False, trusted=False)
        if membership == "source"
        else replace(previous, destination=False, default_destination=False)
    )
    provider.configure(selected)
    return selected


def delete_store(
    provider: StoresFileSystemProvider, target: str, *, connect: ConnectStore | None = None, force: bool = False
) -> StoreRegistration:
    """Delete a store's registry entry. The store itself is never touched."""
    previous = find_store(provider.registrations(), target, connect)
    if previous is None:
        raise ValueError(f"Unknown store {target!r}")
    active = [name for name in ("source", "destination") if getattr(previous, name)]
    if active and not force:
        raise ValueError(
            f"Store {target!r} is still a {' and '.join(active)}. "
            "Run `csp store sources remove` or `csp store destinations remove` first, or pass --force."
        )
    provider.delete(previous)
    return previous
