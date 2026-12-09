"""Bind the SDK file-store reader to immutable Git repository snapshots."""

import hashlib
import json
from dataclasses import dataclass, replace
from functools import partial

from csp_sdk.backend import FetchResult
from csp_sdk.backend.model_errors import stored_data
from csp_sdk.errors import InvalidStoredDataError, NotFoundError, Resource, ResourceKind, UnavailableError
from csp_sdk.model import CraftIndex, CraftTombstone
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME, SearchEntry, catalog_document, stored_summary
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import CspError, InvalidDataError, about
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.index import CRAFT_INDEX_FILENAME, parse_stored_index
from csp_sdk.model.publication import reject_deleted_revision, select_fetch_revision
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    VerifiedContent,
    VerifiedCraftMetadata,
    VerifiedRevision,
    verify_content,
)
from csp_sdk.model.store import CRAFTS_DIR, ROOT, STORE_METADATA_FILENAME, validate_store
from csp_sdk.toolbox.cache import ProjectionCache
from csp_sdk.toolbox.file_store import FileStoreReader, revision_root
from csp_sdk.toolbox.listing import catalog_version
from csp_sdk.toolbox.literal_search import PreparedContent

from csp_backend_github.addressing import store_identity
from csp_backend_github.cache import catalog_cache_key, repository_cache_key
from csp_backend_github.repository import FileSnapshot, Repository, Snapshot, is_index_path

MATERIALIZATION_VERSION = 1


@dataclass(frozen=True)
class MaterializationCaches:
    """Typed caches for verified Craft inputs and their searchable representation."""

    revisions: ProjectionCache[VerifiedRevision]
    metadata: ProjectionCache[VerifiedCraftMetadata]
    content: ProjectionCache[PreparedContent]
    entrypoints: ProjectionCache[VerifiedContent]


class StoreReader:
    """Supply Git snapshot acquisition and bounded file reads to the shared reader."""

    def __init__(
        self,
        repository: Repository,
        catalogs: ProjectionCache[tuple[SearchEntry, ...]] | None = None,
        materials: MaterializationCaches | None = None,
    ) -> None:
        self.repository = repository
        self.catalogs = catalogs
        self.materials = materials

    @stored_data()
    def fetch(self, uri: CraftUri) -> FetchResult | None:
        """Resolve one current index and retrieve its immutable control documents."""
        metadata_path = ROOT + STORE_METADATA_FILENAME
        index_path = f"{ROOT}{CRAFTS_DIR}/{uri.id}/{CRAFT_INDEX_FILENAME}"
        with self.repository.api.read_scope():
            snapshot = self.repository.files(uri.store, {metadata_path: 1_048_576, index_path: 1_048_576})
            if snapshot is None:
                return None
            metadata = snapshot.files[metadata_path].content
            with about(ResourceKind.STORE):
                validate_store(metadata, uri.store, store_identity=store_identity)
            with about(ResourceKind.CRAFT_INDEX):
                index = parse_stored_index(
                    snapshot.files[index_path].content, uri.store, uri.id, store_identity=store_identity
                )
            selected = select_fetch_revision(index, uri)
            if selected not in index.revisions:
                raise NotFoundError("revision is not published", resource=Resource(kind=ResourceKind.REVISION))
            reject_deleted_revision(index, selected)

            def build() -> tuple[VerifiedContent, int]:
                content = self._entrypoint(snapshot, index.id, selected)
                if content.metadata.id != index.id:
                    raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "revision ID does not match index")
                return content, sum(len(file.content) for file in content.files.files)

            if self.materials is None:
                content = build()[0]
            else:
                key = dump(
                    {
                        "kind": "direct-content",
                        "store": str(snapshot.store),
                        "actor": snapshot.actor,
                        "visibility": snapshot.visibility,
                        "id": index.id,
                        "revision": selected,
                    }
                ).decode()
                content = self.materials.entrypoints.memoize(key, build)
            return FetchResult(uri, index, content.files, self.revision_url(snapshot.head, uri, selected))

    def revision_url(self, head: str, uri: CraftUri, selected: str) -> str:
        """Address the selected revision's Craft document at the snapshot's commit."""
        path = revision_root(uri.id, selected) + CRAFT_DOCUMENT_FILENAME
        return self.repository.addressing.parse(uri.store).url(f"blob/{head}/{path}")

    @stored_data()
    def _entrypoint(self, snapshot: FileSnapshot, identity: str, selected: str) -> VerifiedContent:
        prefix = revision_root(identity, selected)
        if self.repository.snapshots is not None:
            content = self.repository.snapshots.read_content(
                (self.repository.host, snapshot.repository, snapshot.tree), prefix, selected
            )
            if content is not None:
                return content
        paths = {prefix + CRAFT_MANIFEST_FILENAME: 65536, prefix + CRAFT_DOCUMENT_FILENAME: 16_777_216}
        result = self.repository.files(snapshot.store, paths, snapshot=snapshot)
        if result is None:
            raise UnavailableError("GitHub file retrieval is unavailable")
        files = RevisionFiles(tuple(replace(result.files[path], path=path.removeprefix(prefix)) for path in paths))
        return verify_content(files, selected)

    def catalog(self, snapshot: Snapshot) -> tuple[SearchEntry, ...]:
        """Return a complete catalog projection bound to an authorized commit."""
        if self.catalogs is None:
            return self._decode_catalog(self._build_catalog(snapshot), snapshot)
        return self.catalogs.resolve(
            self._catalog_key(snapshot),
            lambda: self._build_catalog(snapshot),
            lambda raw: self._decode_catalog(raw, snapshot),
        )

    def catalog_version(self, snapshot: Snapshot) -> str:
        """Identify the catalog of an authorized commit without reading it."""
        return catalog_version(self._catalog_key(snapshot))

    def _catalog_key(self, snapshot: Snapshot) -> str:
        return catalog_cache_key(self.repository.host, snapshot)

    def _catalog_hint_key(self, store: StoreUri) -> str:
        return repository_cache_key(
            self.repository.host,
            "repos/" + self.repository.addressing.parse(store).repository,
            "snapshot",
            "catalog-v1",
        )

    def _cached_catalog(self, store: StoreUri) -> tuple[Snapshot, tuple[SearchEntry, ...]] | None:
        cache = self.repository.cache
        if cache is None or (hint := cache.get(self._catalog_hint_key(store))) is None:
            return None
        try:
            state = json.loads(hint)
            key = state["key"]
            snapshot = Snapshot(
                store,
                "repos/" + self.repository.addressing.parse(store).repository,
                "",
                key["head"],
                key["tree"],
                state["entries"],
                key["actor"],
                key["visibility"],
                writable=False,
                metadata=state["metadata"].encode(),
            )
            encoded_key = self._catalog_key(snapshot)
            if json.loads(encoded_key) != key or (raw := cache.get(encoded_key)) is None:
                return None
            validate_store(snapshot.metadata, store, store_identity=store_identity)
            return snapshot, self._decode_catalog(raw, snapshot)
        except (CspError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def search_catalog(self, store: StoreUri) -> tuple[Snapshot, tuple[SearchEntry, ...]]:
        """Reuse verified summaries only after a current authorization and commit check."""
        store = self.repository.canonical(store)
        cached = self._cached_catalog(store)
        if cached is None:
            snapshot = self.snapshot(store, catalog=True)
        else:
            previous, catalog = cached
            current = self.repository.fresh_snapshot(store)
            if self._catalog_key(current) == self._catalog_key(previous):
                return replace(current, entries=previous.entries, metadata=previous.metadata), catalog
            snapshot = self.repository.lifecycle_snapshot(store, snapshot=current)
            snapshot = replace(snapshot, metadata=self._reader(snapshot).store_metadata())
        snapshot, catalog = self.publication_catalog(snapshot)
        if (cache := self.repository.cache) is not None:
            key = self._catalog_key(snapshot)
            raw = catalog_document(snapshot.store, {entry.uri.id: stored_summary(entry) for entry in catalog})
            cache.put(key, raw)
            entries = {path: entry for path, entry in snapshot.entries.items() if is_index_path(path)}
            cache.put(
                self._catalog_hint_key(store),
                dump({"key": json.loads(key), "entries": entries, "metadata": snapshot.metadata.decode()}),
            )
        return snapshot, catalog

    def _build_catalog(self, snapshot: Snapshot) -> bytes:
        return self._reader(snapshot).catalog(partial(self.metadata, snapshot))

    def _decode_catalog(self, raw: bytes, snapshot: Snapshot) -> tuple[SearchEntry, ...]:
        return self._reader(snapshot).parse_catalog(raw)

    def publication_catalog(self, snapshot: Snapshot) -> tuple[Snapshot, tuple[SearchEntry, ...]]:
        """Use a source-bound catalog or rebuild it from authoritative records."""
        path = ROOT + CRAFT_CATALOG_FILENAME
        with stored_data():
            if path in snapshot.entries and snapshot.catalog_binding is not None:
                try:
                    with stored_data():
                        raw = self.repository.read(snapshot, path, snapshot.entries[path]["size"]).content
                        if self.repository.catalog_fingerprint(snapshot, raw) == snapshot.catalog_binding:
                            return snapshot, self._decode_catalog(raw, snapshot)
                except InvalidStoredDataError:
                    pass
            snapshot = self.repository.publication_snapshot(snapshot)
            self.repository.prefetch(snapshot, [path for path in snapshot.entries if is_index_path(path)])
            indices = self.indices(snapshot)
            self.repository.prefetch(
                snapshot,
                [
                    revision_root(index.id, index.default_revision_digest) + filename
                    for index in indices.values()
                    for filename in (CRAFT_MANIFEST_FILENAME, CRAFT_DOCUMENT_FILENAME)
                ],
            )
            return snapshot, self.catalog(snapshot)

    def snapshot(
        self,
        store: StoreUri,
        *,
        identity: str | None = None,
        catalog: bool = False,
    ) -> Snapshot:
        """Validate store metadata against its resolved location."""
        if identity is not None or catalog:
            snapshot = self.repository.lifecycle_snapshot(store, identity)
        else:
            snapshot = self.repository.snapshot(store)
        return replace(snapshot, metadata=self.store_metadata(snapshot))

    def store_metadata(self, snapshot: Snapshot) -> bytes:
        """Validate canonical store metadata from the selected commit."""
        return self._reader(snapshot).store_metadata()

    def indices(self, snapshot: Snapshot) -> dict[str, CraftIndex]:
        """Load authoritative indices from the selected commit."""
        return self._reader(snapshot).indices()

    def index(self, snapshot: Snapshot, identity: str) -> CraftIndex | None:
        """Load one authoritative index from the selected commit."""
        return self._reader(snapshot).index(identity)

    def record(self, snapshot: Snapshot, identity: str) -> CraftIndex | CraftTombstone | None:
        """Load one authoritative index, or a deleted Craft's tombstone, from the selected commit."""
        return self._reader(snapshot).record(identity)

    def revision(self, snapshot: Snapshot, index: CraftIndex, selected: str) -> VerifiedRevision:
        """Verify native files once per process for an exact revision source set."""

        def build() -> tuple[VerifiedRevision, int]:
            prefix = revision_root(index.id, selected)
            local = self.repository.local_files(snapshot, prefix)
            self.repository.prefetch(
                snapshot, [path for path in snapshot.paths.entries_for(prefix) if path not in local]
            )
            result = self._reader(snapshot, local=local).revision(index, selected)
            return result, sum(len(file.content) for file in result.files.files)

        if self.materials is None:
            return build()[0]
        return self.materials.revisions.memoize(self._revision_key(snapshot, index, selected, "revision"), build)

    def entrypoint(self, snapshot: Snapshot, index: CraftIndex, selected: str) -> VerifiedContent:
        """Acquire only the selected manifest and complete Craft document."""

        def build() -> tuple[VerifiedContent, int]:
            prefix = revision_root(index.id, selected)
            paths = frozenset((prefix + CRAFT_MANIFEST_FILENAME, prefix + CRAFT_DOCUMENT_FILENAME))
            local = self.repository.local_files(snapshot, prefix, paths=paths)
            result = self._reader(snapshot, local=local).content(index, selected)
            return result, sum(len(file.content) for file in result.files.files)

        if self.materials is None:
            return build()[0]
        return self.materials.entrypoints.memoize(self._revision_key(snapshot, index, selected, "entrypoint"), build)

    def metadata(self, snapshot: Snapshot, index: CraftIndex) -> VerifiedCraftMetadata:
        """Cache verified frontmatter after reading the complete Craft document."""

        def build() -> tuple[VerifiedCraftMetadata, int]:
            prefix = revision_root(index.id, index.default_revision_digest)
            self.repository.prefetch(snapshot, [prefix + CRAFT_MANIFEST_FILENAME, prefix + CRAFT_DOCUMENT_FILENAME])
            result = self._reader(snapshot).metadata(index)
            return result, len(result.metadata.raw)

        if self.materials is None:
            return build()[0]
        return self.materials.metadata.memoize(
            self._revision_key(snapshot, index, index.default_revision_digest, "metadata"), build
        )

    def content(self, snapshot: Snapshot, index: CraftIndex, selected: str) -> PreparedContent:
        """Prepare manifest-directed native text after complete SDK verification."""

        def build() -> tuple[PreparedContent, int]:
            local = self.repository.local_files(snapshot, revision_root(index.id, selected))
            result = self._reader(snapshot, local=local).search_content(index, selected)
            size = sum(len(line.encode()) for file in result.files for line in (*file.lines, *file.folded))
            return result, size

        if self.materials is None:
            return build()[0]
        return self.materials.content.memoize(self._revision_key(snapshot, index, selected, "content"), build)

    def _revision_key(self, snapshot: Snapshot, index: CraftIndex, selected: str, kind: str) -> str:
        if selected not in index.revisions:
            raise NotFoundError("revision is not published", resource=Resource(kind=ResourceKind.REVISION))
        reject_deleted_revision(index, selected)
        prefix = revision_root(index.id, selected)
        entries = {path: snapshot.entries[path] for path in snapshot.paths.entries_for(prefix)}
        return dump(
            {
                "kind": kind,
                "version": MATERIALIZATION_VERSION,
                "store": str(snapshot.store),
                "host": self.repository.host,
                "actor": snapshot.actor,
                "visibility": snapshot.visibility,
                "revision": selected,
                "identity": index.id,
                "objects": hashlib.sha256(dump(entries)).hexdigest(),
            }
        ).decode()

    def revision_file(self, snapshot: Snapshot, index: CraftIndex, selected: str, path: str) -> File:
        """Verify the requested immutable file against its published manifest."""
        return self._reader(snapshot).revision_file(index, selected, path)

    def _reader(self, snapshot: Snapshot, *, local: dict[str, bytes] | None = None) -> FileStoreReader:
        return FileStoreReader(
            snapshot.store,
            lambda: snapshot.paths.entries_for(""),
            partial(self.repository.read, snapshot, local=local),
            store_identity=store_identity,
            scoped_entries=snapshot.paths.entries_for,
        )
