"""Bind portable file-store validation to locked filesystem descriptors."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from urllib.parse import quote

from csp_sdk.backend import FetchResult, FileLink, ResolveResult
from csp_sdk.errors import InvalidParameterError, NotFoundError, Resource, ResourceKind
from csp_sdk.model import CraftIndex
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.publication import select_fetch_revision
from csp_sdk.model.revision import File
from csp_sdk.model.store import ROOT, STORE_METADATA_FILENAME
from csp_sdk.toolbox.file_store import FileStoreReader, PrefixIndex, check_file_request, revision_root

from csp_backend_file.audience import observe_audience
from csp_backend_file.filesystem import FileStores, StoreFiles


def _local_url(stores: FileStores, store: StoreUri, path: str) -> str:
    """Address a store-relative path in the backend's filesystem namespace."""
    return stores.path(store).as_uri().rstrip("/") + "/" + quote(path, safe="/")


def store_browser_url(stores: FileStores, store: StoreUri) -> str:
    """Address the store metadata document."""
    return _local_url(stores, store, ROOT + STORE_METADATA_FILENAME)


def revision_browser_url(stores: FileStores, uri: CraftUri, selected: str) -> str:
    """Address the selected revision's Craft document."""
    return _local_url(stores, uri.store, revision_root(uri.id, selected) + CRAFT_DOCUMENT_FILENAME)


def reader(files: StoreFiles, store: StoreUri) -> FileStoreReader:
    """Keep listing and bounded reads within the caller's store lock."""
    cached: dict[str, File] = {}
    entries: dict[str, dict] = {}
    prefixes: PrefixIndex | None = None

    def listing(prefix: str = "") -> dict:
        nonlocal prefixes
        if prefix not in entries:
            if prefix and "" in entries:
                if prefixes is None:
                    prefixes = PrefixIndex(entries[""])
                entries[prefix] = dict(prefixes.entries_for(prefix))
            else:
                entries[prefix] = files.entries(prefix.removeprefix(ROOT))
        return entries[prefix]

    def read(path: str, maximum: int, expected_size: int | None = None) -> File:
        if path not in cached:
            cached[path] = files.read(path.removeprefix(ROOT), maximum)
        file = cached[path]
        if len(file.content) > maximum:
            raise InvalidDataError(path, "file exceeds size limit")
        if expected_size is not None and len(file.content) != expected_size:
            raise InvalidDataError(path, "file size differs from manifest")
        return replace(file, path=path)

    return FileStoreReader(store, listing, read, scoped_entries=listing)


class FileRetrieval:
    """Read published revisions under a shared store lock."""

    def __init__(self, stores: FileStores) -> None:
        self.stores = stores
        self._scope: ContextVar[tuple[ExitStack, dict[StoreUri, FileStoreReader]] | None] = ContextVar(
            "file_fetch_scope", default=None
        )

    @contextmanager
    def fetch_scope(self) -> Iterator[None]:
        """Share one locked snapshot per store within a fetch-only operation or frame."""
        if self._scope.get() is not None:
            yield
            return
        with ExitStack() as stack:
            token = self._scope.set((stack, {}))
            try:
                yield
            finally:
                self._scope.reset(token)

    @contextmanager
    def _source(self, store: StoreUri) -> Iterator[FileStoreReader]:
        scope = self._scope.get()
        if scope is not None:
            stack, readers = scope
            if store not in readers:
                readers[store] = reader(stack.enter_context(self.stores.open(store)), store)
            yield readers[store]
        else:
            with self.stores.open(store) as files:
                yield reader(files, store)

    @staticmethod
    def _index(source: FileStoreReader, uri: CraftUri) -> CraftIndex:
        index = source.index(uri.id)
        if index is None:
            raise NotFoundError("Craft is not published", resource=Resource(kind=ResourceKind.CRAFT))
        return index

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Return the manifest, verified entrypoint and current publication state."""
        with self._source(uri.store) as source:
            source.store_metadata()
            index = self._index(source, uri)
            selected = select_fetch_revision(index, uri)
            return FetchResult(
                uri, index, source.content(index, selected).files, revision_browser_url(self.stores, uri, selected)
            )

    def fetch_revision(self, uri: CraftUri) -> FetchResult:
        """Retrieve every file for source verification during publication."""
        with self._source(uri.store) as source:
            source.store_metadata()
            index = self._index(source, uri)
            selected = uri.digest or index.default_revision_digest
            return FetchResult(
                uri, index, source.revision(index, selected).files, revision_browser_url(self.stores, uri, selected)
            )

    def fetch_file(self, uri: CraftUri, path: str) -> File:
        """Retrieve a pinned published file without reading unrelated payloads."""
        selected = check_file_request(uri, path)
        with self._source(uri.store) as source:
            source.store_metadata()
            return source.revision_file(self._index(source, uri), selected, path)

    def file_link(self, uri: CraftUri, file: File) -> FileLink:
        """Locate verified bytes in a pinned revision under the configured directories."""
        if uri.digest is None:
            raise InvalidParameterError("file links require a pinned CraftUri")
        with self._source(uri.store):
            url = _local_url(self.stores, uri.store, revision_root(uri.id, uri.digest) + file.path)
            return FileLink(file.path, url, uri, len(file.content))


class FileResolution:
    """Resolve canonical store metadata and OS-audience scope."""

    def __init__(self, stores: FileStores) -> None:
        self.stores = stores

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Check access and canonical store documents without reading Crafts."""
        with self.stores.open(store) as files:
            metadata = reader(files, store).store_metadata()
            audience = observe_audience(self.stores, store, files)
            return ResolveResult(metadata, audience, store_browser_url(self.stores, store))
