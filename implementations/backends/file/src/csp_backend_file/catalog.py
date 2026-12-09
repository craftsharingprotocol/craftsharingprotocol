"""Serve a file store's Craft catalog from its persisted projection when it is current."""

import hashlib
import os
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from uuid import uuid4

from csp_sdk.model import CraftIndex
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME, SearchEntry
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import File, VerifiedCraftMetadata
from csp_sdk.model.store import CRAFTS_DIR, ROOT
from csp_sdk.toolbox.file_store import INDEX_PATH_PARTS, FileStoreReader
from csp_sdk.toolbox.listing import CatalogIndex, CatalogPager, catalog_version

from csp_backend_file.filesystem import FileStores, StoreFiles
from csp_backend_file.reading import reader, revision_browser_url
from csp_backend_file.transaction import write_file

MAX_CATALOG_BYTES = 64 * 1024 * 1024
CATALOG_PATH = ROOT + CRAFT_CATALOG_FILENAME

Metadata = Callable[[StoreFiles, FileStoreReader, CraftIndex], VerifiedCraftMetadata]


def _index_paths(entries: Mapping[str, str]) -> list[str]:
    return [
        path
        for path in entries
        if path.startswith(ROOT + CRAFTS_DIR + "/")
        and path.endswith("/" + CRAFT_INDEX_FILENAME)
        and len(path.split("/")) == INDEX_PATH_PARTS
    ]


class FileCatalogs:
    """Read `crafts_catalog.json` without opening Craft indexes, and rebuild it only when stale.

    The persisted catalog is current when it is newer than every Craft index and covers exactly
    the listed Crafts. Writes remove it; a writable registration saves the next rebuild.
    """

    def __init__(self, stores: FileStores, metadata: Metadata, pager: CatalogPager, *, writable: bool) -> None:
        self.stores, self.metadata, self.pager, self.writable = stores, metadata, pager, writable

    def index(self, store: StoreUri) -> CatalogIndex:
        """Return the store's catalog index, reading only the persisted projection when it is current."""
        with self.stores.open(store) as files:
            source = reader(files, store)
            source.store_metadata()
            entries = source.entries()
            if (index := self._persisted(store, files, source, entries)) is not None:
                return index
            raw = source.catalog(lambda craft: self.metadata(files, source, craft))
            parsed = source.parse_catalog(raw)
            state = files.signature(_index_paths(entries))
        index = self._index(store, raw, lambda: parsed)
        if self.writable:
            self._save(store, raw, state)
        return index

    def _persisted(
        self, store: StoreUri, files: StoreFiles, source: FileStoreReader, entries: Mapping[str, str]
    ) -> CatalogIndex | None:
        if CATALOG_PATH not in entries:
            return None
        written = files.changed_ns(CATALOG_PATH)
        if any(files.changed_ns(path) >= written for path in _index_paths(entries)):
            return None
        try:
            raw = files.read(CRAFT_CATALOG_FILENAME, MAX_CATALOG_BYTES).content
            index = self._index(store, raw, lambda: source.parse_catalog(raw))
            source.validate_catalog_membership(index.positions)
        except CspError:
            return None
        return index

    def _index(self, store: StoreUri, raw: bytes, entries: Callable[[], Iterable[SearchEntry]]) -> CatalogIndex:
        version = catalog_version(str(store), hashlib.sha256(raw).hexdigest())
        stores = self.stores
        return self.pager.cached(store, version) or self.pager.index(
            store,
            version,
            entries,
            browser_url=lambda entry: revision_browser_url(stores, entry.uri, entry.default_revision_digest),
        )

    def _save(self, store: StoreUri, raw: bytes, state: str) -> None:
        """Replace the persisted catalog atomically, unless a Craft index changed since the rebuild."""
        with self.stores.open(store, write=True) as files:
            current = reader(files, store).entries()
            if files.signature(_index_paths(current)) != state:
                return
            staged = f".{CRAFT_CATALOG_FILENAME}.{uuid4().hex}"
            try:
                write_file(files.fd, File(staged, raw))
                os.replace(staged, CRAFT_CATALOG_FILENAME, src_dir_fd=files.fd, dst_dir_fd=files.fd)
                os.fsync(files.fd)
            except OSError:
                with suppress(OSError):
                    os.unlink(staged, dir_fd=files.fd)
