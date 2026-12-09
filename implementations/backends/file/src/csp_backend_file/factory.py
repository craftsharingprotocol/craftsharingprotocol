"""Application composition root for one trusted file backend registration."""

from datetime import UTC, datetime
from pathlib import Path
from sys import maxsize
from threading import RLock

from csp_sdk.backend import (
    DEFAULT_FILE_LINK_MIN_SIZE,
    BackendOperations,
    FileLinkPolicy,
    StaticBackend,
    StdioRegistration,
)
from csp_sdk.model import UserUri
from csp_sdk.toolbox.cache import ProjectionCache
from csp_sdk.toolbox.publication import PublicationChecks

from csp_backend_file.filesystem import FileStores
from csp_backend_file.lifecycle import FileLifecycle
from csp_backend_file.provisioning import FileStoreCreation
from csp_backend_file.publication import FilePublication, StoreWriter
from csp_backend_file.reading import FileResolution, FileRetrieval
from csp_backend_file.search import FileSearch
from csp_backend_file.store_search import FileStoreSearch


class BackendFactory:
    """Cache a backend for the lifetime of an application's explicit store registration."""

    def __init__(self, *, file_link_min_size: int = DEFAULT_FILE_LINK_MIN_SIZE) -> None:
        self._backend: StaticBackend | None = None
        self._registration: tuple[tuple[Path, ...], UserUri | None] | None = None
        self._lock = RLock()
        self._file_link_policy = FileLinkPolicy(min_size=file_link_min_size)

    @staticmethod
    def file_stdio(*, roots: tuple[Path, ...], user_uri: str | None = None) -> StdioRegistration:
        """Register a subprocess with canonical directory roots and an explicit write identity."""
        addressing = FileStores(roots).addressing
        actor = UserUri(user_uri) if user_uri is not None else None
        command = (
            "csp-backend-file",
            "serve",
            "--stdio",
            *(arg for root in addressing.roots for arg in ("--root", str(root))),
            *(("--user-uri", actor) if actor is not None else ()),
        )
        return StdioRegistration(addressing=addressing, command=command)

    def file(self, *, roots: tuple[Path, ...], user_uri: str | None = None) -> StaticBackend:
        """Return the registered backend; replacing dependencies requires another factory."""
        actor = UserUri(user_uri) if user_uri is not None else None
        with self._lock:
            if self._backend is None:
                stores = FileStores(roots)
                store_search = FileStoreSearch(stores)
                retrieval = FileRetrieval(stores)
                search = FileSearch(
                    stores,
                    store_search.store_uris,
                    ProjectionCache(max_entries=maxsize),
                    ProjectionCache(max_entries=maxsize),
                    writable=bool(actor),
                )
                writer = StoreWriter(stores, actor, lambda: datetime.now(UTC)) if actor else None
                publication = FilePublication(writer, PublicationChecks(retrieval.fetch_revision)) if writer else None
                lifecycle = FileLifecycle(writer) if writer else None
                operations = BackendOperations(
                    fetch=retrieval.fetch,
                    fetch_file=retrieval.fetch_file,
                    file_link=self._file_link_policy.wrap(retrieval.file_link),
                    fetch_scope=retrieval.fetch_scope,
                    search=search.search,
                    list_crafts=search.list_crafts,
                    search_stores=store_search.search_stores,
                    publish=publication.publish if publication else None,
                    update=publication.update if publication else None,
                    deprecate=lifecycle.deprecate if lifecycle else None,
                    revoke=lifecycle.revoke if lifecycle else None,
                    delete=lifecycle.delete if lifecycle else None,
                    delete_revision=lifecycle.delete_revision if lifecycle else None,
                    whoami=lambda _store_uri_prefix: actor,
                    resolve=FileResolution(stores).resolve,
                    create_store=FileStoreCreation(stores).create if writer else None,
                )
                self._backend = StaticBackend(operations, stores.addressing)
                self._registration = roots, actor
            elif (roots, actor) != self._registration:
                raise ValueError("registration already exists; construct a new factory to replace dependencies")
            return self._backend
