"""Resolve and persist the workspace's canonical user identities."""

from __future__ import annotations

from typing import TYPE_CHECKING

from csp_sdk.backend.addressing import scope_mismatch, validate_connection_scopes
from csp_sdk.errors import OperationError, UnauthenticatedError
from csp_sdk.model import UserUri
from csp_sdk.model.identity import StoreUri, exact_store
from pydantic import ValidationError

from csp.clock import Clock
from csp.local_ids import new_local_user_id
from csp.ops.backend_connection import server_addressing, serves_store
from csp.ops.identity import identity_error_message, identity_host, verify_gh_access
from csp.ops.results import error_text
from csp.store_uri import path_covers, store_host, store_path
from csp.workspace.cache import IdentityCache, IdentityCacheEntry
from csp.workspace.config import DraftStoreConfig

if TYPE_CHECKING:
    from csp.formats.servers import ServerDef
    from csp.providers.protocols import HostProvider
    from csp.workspace import Workspace

_IDENTITY_CACHE_TTL_SECONDS = 24 * 60 * 60


class Identity:
    """Workspace identity selection, configuration and authenticated account discovery."""

    def __init__(self, ws: Workspace, *, host_provider: HostProvider, clock: Clock) -> None:
        self._ws = ws
        self._host_provider = host_provider
        self._clock = clock

    def resolve(self, *, host: str | None = None, refresh: bool = False) -> UserUri:
        """Select an override, configured actor, fresh cached actor, or authenticated account.

        Host matching is case-insensitive and actor spelling is preserved. An omitted
        host comes from the GitHub publishing destinations, preferring Enterprise.
        Refresh bypasses the per-host 24-hour cache while keeping explicit pins.
        """
        override = self._ws.user_id_override
        if override is not None and (host is None or override.host.lower() == host.lower()):
            return override
        target_host = host or self._host()
        configured = next(
            (value for name, value in self.configured().items() if name.lower() == target_host.lower()), None
        )
        if configured is not None:
            return configured
        return self._discovered(target_host, refresh=refresh)

    def _discovered(self, host: str, *, refresh: bool) -> UserUri:
        cache = self._ws.identity_cache()
        cached = cache.load()
        if not refresh:
            entry = cached.hosts.get(host) if cached else None
            if entry is not None and (self._clock.timestamp() - entry.ts) <= _IDENTITY_CACHE_TTL_SECONDS:
                return UserUri(entry.user_id)
        login = self._host_provider.current_user(host=host)
        if not login:
            raise UnauthenticatedError(identity_error_message(host))
        actor = UserUri(f"{host}/{login}")
        hosts = dict(cached.hosts) if cached else {}
        hosts[host] = IdentityCacheEntry(user_id=actor, ts=self._clock.timestamp())
        cache.save(IdentityCache(hosts=hosts))
        return actor

    def draft_user_uri(self) -> UserUri | None:
        """Return ``draft_store.user_uri``, or ``None`` when no draft identity has been chosen."""
        return self._ws.config_fs_provider().load().draft_store.user_uri

    def draft(self) -> UserUri:
        """Return the identity drafts are written as.

        Raises ``UnauthenticatedError`` when none has been chosen, which ``csp init workspace`` does.
        """
        configured = self.draft_user_uri()
        if configured is None:
            raise UnauthenticatedError(
                "no identity is set for the draft store; run `csp init workspace` or "
                "`csp config set draft_store.user_uri <identity>`"
            )
        return configured

    def choose_draft(self, user_uri: str | None = None) -> UserUri:
        """Save the identity drafts are written as and return it.

        An explicit *user_uri* replaces any saved one. Without it, a saved identity is kept, and
        otherwise a new local one is generated. The update holds the configuration lock that
        ``csp config set`` takes, so a concurrent change to other settings is not overwritten.
        """
        explicit = UserUri(user_uri) if user_uri is not None else None
        provider = self._ws.config_fs_provider()
        with self._ws.events.consent_lock():
            config = provider.load()
            chosen = explicit or config.draft_store.user_uri or UserUri(new_local_user_id())
            if chosen != config.draft_store.user_uri:
                draft = DraftStoreConfig(store_uri=config.draft_store.store_uri, user_uri=chosen)
                provider.save(config.model_copy(update={"draft_store": draft}))
        return chosen

    def _user_ids(self) -> dict[str, UserUri]:
        try:
            user_ids = self._ws.config_fs_provider().load().user_ids
        except ValidationError as exc:
            if any(error["loc"] and error["loc"][0] == "user_ids" for error in exc.errors()):
                raise
            return {}
        except (OSError, ValueError):
            return {}
        return dict(user_ids)

    def configured(self) -> dict[str, UserUri]:
        """Return configured per-host actors without consulting authentication or cached discovery."""
        return {key: value for key, value in self._user_ids().items() if not key.startswith("/")}

    def _directory_identity(self, store: StoreUri) -> UserUri | None:
        """Return the actor bound to the longest directory key that covers a store with no host."""
        path = store_path(store)
        matches = [
            (key, value) for key, value in self._user_ids().items() if key.startswith("/") and path_covers(key, path)
        ]
        return max(matches, key=lambda item: len(item[0]))[1] if matches else None

    def store_users(self, *stores: StoreUri) -> dict[StoreUri, UserUri]:
        """Return local account selections for known stores and explicit request targets."""
        entries = self._ws.vault.stores_fs_provider().registrations()
        users = {entry.uri: entry.user_uri for entry in entries if entry.user_uri is not None}
        if (override := self._ws.user_id_override) is not None:
            for store in (*stores, *(entry.uri for entry in entries)):
                if (host := store_host(store)) and host.lower() == override.host.lower():
                    users[exact_store(store)] = override
        return users

    def write_account(self, store: StoreUri) -> UserUri | None:
        """Select the configured account for a write, or let GitHub bind its saved account."""
        account, _ = self._write_account(store)
        return account

    def resolve_for_store(self, store: StoreUri) -> UserUri:
        """Resolve the actor for a store before preparing content attributed to it."""
        account, server = self._write_account(store)
        if server is not None and server.is_github:
            from csp.workspace.backend_connection import connect_store, store_actor

            with connect_store(self._ws, store, user_uri=account) as client:
                return store_actor(client, store, configured=account)
        assert account is not None
        return account

    def _write_account(self, store: StoreUri) -> tuple[UserUri | None, ServerDef | None]:
        if self._ws.is_draft_store(store):
            return self.draft(), None
        servers = self._ws.rpc_servers()
        matches = [(name, entry) for name, entry in servers.items() if serves_store(name, entry, store)]
        if not matches:
            raise scope_mismatch()
        if len(matches) > 1:
            validate_connection_scopes(
                {name: (name, entry) for name, entry in servers.items()},
                addressing=lambda pair: server_addressing(*pair),
            )
        server = matches[0][1]
        selected = self.store_users(store).get(exact_store(store))
        host = store_host(store)
        if server.is_github:
            if selected is not None:
                return selected, server
            account = server.github_account()
            if account is not None and account.host.lower() == host.lower():
                return account, server
            return None, server
        configured = self._ws.user_id_override or selected or server.user_uri
        if not host:
            configured = configured or self._directory_identity(store)
            if server.is_file:
                configured = configured or server.command_account()
        if configured is not None:
            return configured, server
        fix = (
            "`user_uri` in servers.yml or stores.yml"
            if host
            else f"`csp config set user_ids '{store_path(store)}=<identity>'`"
        )
        raise UnauthenticatedError(f"no identity for {store}. Set one the backend accepts with {fix}.")

    def all(self, *, refresh: bool = False) -> dict[str, UserUri]:
        """Return configured actors and the resolved default when authentication is available."""
        identities = self.configured()
        try:
            actor = self.resolve(refresh=refresh)
        except (UnauthenticatedError, OSError, ValueError):
            actor = None
        if actor is not None and not any(host.lower() == actor.host.lower() for host in identities):
            identities[actor.host] = actor
        return identities

    def discoverable(self) -> dict[str, UserUri]:
        """Return actors for every host known to the authenticated account backend."""
        try:
            hosts = self._host_provider.configured_hosts()
        except (RuntimeError, OSError):
            return {}
        identities: dict[str, UserUri] = {}
        for host in hosts:
            try:
                login = self._host_provider.current_user(host=host)
            except UnauthenticatedError:
                continue
            if login:
                identities[host] = UserUri(f"{host}/{login}")
        return identities

    def github_destinations(self) -> tuple[StoreUri, ...]:
        """Return publishing destinations served by explicitly configured GitHub backends."""
        servers = self._ws.rpc_servers()
        return tuple(
            registration.uri
            for registration in self._ws.vault.stores_fs_provider().registrations()
            if registration.destination
            and any(entry.is_github and serves_store(name, entry, registration.uri) for name, entry in servers.items())
        )

    def _host(self) -> str:
        try:
            return identity_host(self.github_destinations())
        except (OSError, AttributeError):
            from csp.providers.github.github_urls import GITHUB_HOST

            return GITHUB_HOST

    def set(self, user_id: str, *, remove: bool = False) -> tuple[UserUri, str | None]:
        """Persist an actor, warning on an authentication mismatch, or remove its host's pin."""
        actor = UserUri(user_id)
        host = actor.host
        provider = self._ws.config_fs_provider()
        config = provider.load()
        user_ids = {name: value for name, value in config.user_ids.items() if name.lower() != host.lower()}
        if remove:
            warning = None if len(user_ids) != len(config.user_ids) else f"No identity configured for {host}."
        else:
            try:
                warning = verify_gh_access(self._host_provider.current_user(host=host), actor)
            except (OperationError, OSError) as exc:
                warning = error_text(exc)
            user_ids[host] = actor
        provider.save(config.model_copy(update={"user_ids": user_ids}))
        return actor, warning
