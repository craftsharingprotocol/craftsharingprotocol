"""Compose one backend per configured GitHub host and cache one composition per host set."""

import os
import shutil
import time
from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from threading import RLock
from types import TracebackType
from typing import TYPE_CHECKING, Self

import httpx
from csp_sdk.backend import (
    DEFAULT_FILE_LINK_MIN_SIZE,
    Backend,
    BackendOperations,
    FileLinkPolicy,
    StaticBackend,
    StdioRegistration,
    UriPrefixAddressing,
)
from csp_sdk.client.connections import Connection, Connections
from csp_sdk.model.identity import UserUri
from csp_sdk.toolbox.cache import HotCache, ProjectionCache
from csp_sdk.toolbox.publication import PublicationChecks

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.api import GitHubApi, HttpApi
from csp_backend_github.cache import (
    MAX_CACHE_BYTES,
    MAX_CACHE_ENTRIES,
    MAX_CACHE_ENTRY_BYTES,
    cache_bounds,
    default_cache_dir,
)
from csp_backend_github.content_search import GitHubContentSearch
from csp_backend_github.crafts import GitHubLifecycle, GitHubPublication, GitHubRetrieval
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.listing import GitHubListing
from csp_backend_github.repository import Repository
from csp_backend_github.search import STORE_SEARCH_CACHE_BYTES, STORE_SEARCH_CACHE_ENTRIES, GitHubStoreSearch
from csp_backend_github.store_reader import MaterializationCaches, StoreReader
from csp_backend_github.stores import GitHubResolution, GitHubStoreCreation, GitHubStoreUpdate
from csp_backend_github.transactions import StoreWriter

if TYPE_CHECKING:
    from csp_sdk.model.catalog import SearchEntry


def _policy(hosts: tuple[str, ...]) -> GitHubAddressing:
    if not isinstance(hosts, tuple):
        raise TypeError("configured hosts must be an immutable tuple")
    if not hosts:
        raise ValueError("configured hosts must be nonempty")
    return GitHubAddressing(*hosts)


class BackendFactory:
    """Inject one factory at startup; hosts come from local configuration, never remote content.

    FileLink minimum size is configured as positive integer MiB.
    """

    def __init__(
        self,
        snapshots: FilesystemSnapshots | None = None,
        *,
        file_link_min_size: int = DEFAULT_FILE_LINK_MIN_SIZE,
        cache_max_bytes: int = MAX_CACHE_BYTES,
        cache_max_entries: int = MAX_CACHE_ENTRIES,
        cache_max_entry_bytes: int = MAX_CACHE_ENTRY_BYTES,
    ) -> None:
        self._cache_max_bytes, self._cache_max_entries, self._cache_max_entry_bytes = cache_bounds(
            cache_max_bytes, cache_max_entries, cache_max_entry_bytes
        )
        self._file_link_policy = FileLinkPolicy(min_size=file_link_min_size)
        self._backends: dict[tuple[frozenset[str], Path | None, bool, UserUri | None, bool], Backend] = {}
        self._lock = RLock()
        self._snapshots = snapshots
        self._clients = ExitStack()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close factory-owned HTTP pools; injected transports remain caller-owned."""
        self._clients.close()

    def github(  # noqa: PLR0913
        self,
        *,
        hosts: tuple[str, ...] = ("github.com",),
        apis: Mapping[str, GitHubApi] | None = None,
        cache_dir: Path | None = None,
        cache_enabled: bool = True,
        user_uri: UserUri | None = None,
        bind_account: bool = False,
    ) -> Backend:
        """Return one connection per configured host, composed by the SDK's `Connections`."""
        addressing = _policy(hosts)
        transports = {host.lower(): api for host, api in (apis or {}).items()}
        if len(transports) != len(apis or {}):
            raise ValueError("API dependencies contain duplicate host aliases")
        if not transports.keys() <= addressing.hosts:
            raise ValueError("API dependencies must belong to configured hosts")
        user_host = user_uri.host.lower() if user_uri else None
        if user_host is not None and (user_host not in addressing.hosts or user_host in transports):
            raise ValueError("user_uri must name a configured GitHub host with a factory-owned API")
        with self._lock:
            key = addressing.hosts, cache_dir if cache_enabled else None, cache_enabled, user_uri, bind_account
            if key in self._backends:
                if apis is not None:
                    raise ValueError("registration already exists; construct a new factory to replace dependencies")
                return self._backends[key]
            for host in sorted(addressing.hosts - transports.keys()):
                executable = shutil.which("gh")
                if executable is None:
                    raise RuntimeError("GitHub CLI is required for this backend registration")
                client = self._clients.enter_context(httpx.Client(timeout=60))
                user = user_uri.username if user_uri is not None and host == user_host else None
                transports[host] = HttpApi(host, executable, os.environ, client, user=user, bind_account=bind_account)
            snapshots = (
                (
                    self._snapshots
                    or FilesystemSnapshots(
                        cache_dir or default_cache_dir(),
                        max_bytes=self._cache_max_bytes,
                        max_entries=self._cache_max_entries,
                        max_entry_bytes=self._cache_max_entry_bytes,
                    )
                )
                if cache_enabled
                else None
            )
            readers = {}
            for host, api in sorted(transports.items()):
                cache = (
                    HotCache(snapshots, max_bytes=self._cache_max_bytes, max_entries=self._cache_max_entries)
                    if snapshots is not None
                    else None
                )
                repository = Repository(api, GitHubAddressing(host), cache, snapshots=snapshots)
                catalogs: ProjectionCache[tuple[SearchEntry, ...]] | None = (
                    ProjectionCache(cache, max_bytes=self._cache_max_bytes, max_entries=self._cache_max_entries)
                    if cache
                    else None
                )
                materials = (
                    MaterializationCaches(
                        ProjectionCache(max_bytes=self._cache_max_bytes, max_entries=self._cache_max_entries),
                        ProjectionCache(max_bytes=self._cache_max_bytes, max_entries=self._cache_max_entries),
                        ProjectionCache(max_bytes=self._cache_max_bytes, max_entries=self._cache_max_entries),
                        ProjectionCache(max_bytes=self._cache_max_bytes, max_entries=self._cache_max_entries),
                    )
                    if cache
                    else None
                )
                readers[host] = StoreReader(repository, catalogs, materials)
            retrievals = {host: GitHubRetrieval(reader) for host, reader in readers.items()}
            # Publication checks verify a pinned source on any configured host.
            sources = Connections(
                {
                    host: Connection(
                        backend=StaticBackend(
                            BackendOperations(fetch=retrievals[host].fetch_revision), reader.repository.addressing
                        )
                    )
                    for host, reader in readers.items()
                }
            )
            checks = PublicationChecks(sources.operations.fetch, store_identity=addressing.store_identity)
            connections = {}
            for host, reader in readers.items():
                retrieval = retrievals[host]
                writer = StoreWriter(reader, lambda: datetime.now(UTC), time.sleep)
                publication = GitHubPublication(writer, checks)
                lifecycle = GitHubLifecycle(writer)
                store_search = GitHubStoreSearch(
                    reader.repository,
                    ProjectionCache(max_bytes=STORE_SEARCH_CACHE_BYTES, max_entries=STORE_SEARCH_CACHE_ENTRIES)
                    if cache_enabled
                    else None,
                    time.monotonic,
                )
                operations = BackendOperations(
                    fetch=retrieval.fetch,
                    fetch_file=retrieval.fetch_file,
                    fetch_file_link=partial(retrieval.fetch_file_link, policy=self._file_link_policy),
                    fetch_scope=retrieval.fetch_scope,
                    publish=publication.publish,
                    update=publication.update,
                    deprecate=lifecycle.deprecate,
                    revoke=lifecycle.revoke,
                    delete=lifecycle.delete,
                    delete_revision=lifecycle.delete_revision,
                    search=GitHubContentSearch(reader, store_search.store_uris).search,
                    list_crafts=GitHubListing(reader).list_crafts,
                    whoami=reader.repository.whoami,
                    resolve=GitHubResolution(reader).resolve,
                    update_store=GitHubStoreUpdate(writer).update,
                    create_store=GitHubStoreCreation(reader).create,
                    search_stores=store_search.search_stores,
                )
                connections[host] = Connection(backend=StaticBackend(operations, reader.repository.addressing))
            backend = StaticBackend(Connections(connections).operations, addressing)
            self._backends[key] = backend
            return backend

    @staticmethod
    def github_stdio(
        *,
        hosts: tuple[str, ...] = ("github.com",),
        command: tuple[str, ...] | None = None,
    ) -> StdioRegistration:
        """Supply trusted process configuration with the same GitHub address defaults."""
        addressing = _policy(hosts)
        if command is None:
            command = (
                "csp-backend-github",
                "serve",
                "--stdio",
                *(argument for host in sorted(addressing.hosts) for argument in ("--host", host)),
            )
        return StdioRegistration(command=command, addressing=UriPrefixAddressing(*addressing.scope))
