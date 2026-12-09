"""Read the CSP file representation through a snapshot-bound storage adapter."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from typing import Literal, Protocol

from csp_sdk.backend.model_errors import stored
from csp_sdk.errors import (
    DeletedError,
    ErrorReason,
    InvalidParameterError,
    NotFoundError,
    OperationError,
    Resource,
    ResourceKind,
)
from csp_sdk.model import CraftIndex, CraftTombstone
from csp_sdk.model.catalog import SearchEntry, catalog_document, parse_catalog
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, craft_id, exact_store
from csp_sdk.model.index import CRAFT_INDEX_FILENAME, parse_stored, parse_stored_index
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    Manifest,
    RevisionFiles,
    VerifiedContent,
    VerifiedCraftMetadata,
    VerifiedRevision,
    catalog_summary,
    check_path,
    file_resource,
    inspect_manifest,
    verify_content,
    verify_file,
    verify_metadata,
    verify_revision,
    verify_revision_files,
)
from csp_sdk.model.store import (
    CRAFTS_DIR,
    REVISIONS_DIR,
    ROOT,
    STORE_METADATA_FILENAME,
    validate_store,
)
from csp_sdk.toolbox.literal_search import PreparedContent, PreparedFile, prepare_file

INDEX_PATH_PARTS = 4


def check_storage_path(path: str) -> None:
    """Validate storage components independently of portable revision filenames."""
    if (
        not isinstance(path, str)
        or not path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or "\\" in path
        or any(char < " " or char == "\x7f" for char in path)
    ):
        raise InvalidDataError("path", "expected a canonical storage-relative path")


@contextmanager
def _reading(resource: Resource) -> Iterator[None]:
    """Name the resource of adapter and model failures, and report model failures as stored data."""
    try:
        yield
    except OperationError as exc:
        if exc.resource is None:
            exc.details.resource = resource
        raise
    except CspError as exc:
        if exc.resource is None:
            exc.resource = resource
        raise stored(exc) from exc


def revision_root(identity: str, selected: str) -> str:
    """Locate a revision's immutable directory in the store tree."""
    return f"{ROOT}{CRAFTS_DIR}/{identity}/{REVISIONS_DIR}/{selected.removeprefix('sha256:')}/"


def check_file_request(uri: CraftUri, path: str) -> str:
    """Require a pinned revision and a safe bundle-relative path; return its digest."""
    if uri.digest is None:
        raise InvalidParameterError("file retrieval requires a pinned CraftUri")
    try:
        check_path(path)
    except CspError as exc:
        raise InvalidParameterError("file retrieval requires a safe bundle-relative path") from exc
    return uri.digest


def _check_revision(index: CraftIndex, selected: str) -> None:
    if selected not in index.revisions:
        raise NotFoundError("revision is not published", resource=Resource(kind=ResourceKind.REVISION))
    if index.revisions[selected].deleted is not None:
        raise DeletedError("revision was deleted", resource=Resource(kind=ResourceKind.REVISION))


class ReadFile(Protocol):
    """Read regular files from one immutable snapshot, enforcing bounds before loading.

    Reject symlinks and special files. Return exact bytes and executable state.
    Missing required files raise InvalidStoredDataError; malformed or
    oversized files raise InvalidDataError. Never resolve a moving storage head.
    """

    def __call__(self, path: str, maximum: int, expected_size: int | None = None) -> File:
        """Read at most maximum bytes, requiring expected_size when supplied."""
        ...


class PrefixIndex:
    """Group one complete listing by directory prefix for repeated scoped reads."""

    def __init__(self, entries: Mapping[str, Literal["file", "directory"]]) -> None:
        self._groups: dict[str, dict[str, Literal["file", "directory"]]] = {"": dict(entries)}
        for path, kind in entries.items():
            parts = path.split("/")
            for length in range(1, len(parts)):
                prefix = "/".join(parts[:length]) + "/"
                self._groups.setdefault(prefix, {})[path] = kind

    def entries_for(self, prefix: str) -> Mapping[str, Literal["file", "directory"]]:
        """Return descendants of one directory without scanning unrelated entries."""
        return self._groups.get(prefix, {})


class FileStoreReader:
    """Interpret a complete file listing and bounded reads from the same snapshot.

    Paths are relative to the storage root, including the .csp_store/ prefix.
    Include directories, even empty ones, and all non-directory entries as files.
    The read adapter must reject non-regular files when requested.
    """

    def __init__(
        self,
        store: StoreUri,
        entries: Callable[[], Mapping[str, Literal["file", "directory"]]],
        read: ReadFile,
        *,
        store_identity: StoreIdentity = exact_store,
        scoped_entries: Callable[[str], Mapping[str, Literal["file", "directory"]]] | None = None,
    ) -> None:
        self.store, self.entries, self.read = store, entries, read
        self.store_identity = store_identity
        self._scoped_entries = scoped_entries
        self._prefix_index: PrefixIndex | None = None

    def entries_for(self, prefix: str) -> Mapping[str, Literal["file", "directory"]]:
        """List one directory from a scoped adapter or a shared snapshot prefix index."""
        if self._scoped_entries is not None:
            return self._scoped_entries(prefix)
        if self._prefix_index is None:
            self._prefix_index = PrefixIndex(self.entries())
        return self._prefix_index.entries_for(prefix)

    def store_metadata(self) -> bytes:
        """Validate and return exact canonical store metadata bytes."""
        with _reading(Resource(kind=ResourceKind.STORE)):
            metadata = self.read(ROOT + STORE_METADATA_FILENAME, 1_048_576)
            if metadata.executable:
                raise InvalidDataError(STORE_METADATA_FILENAME, "metadata must not be executable")
            validate_store(metadata.content, self.store_identity(self.store))
            return metadata.content

    def index(self, identity: str) -> CraftIndex | None:
        """Read one authoritative index without validating unrelated Crafts."""
        if self._has_record(identity):
            with _reading(Resource(kind=ResourceKind.CRAFT_INDEX)):
                return self._read_index(identity)
        return None

    def record(self, identity: str) -> CraftIndex | CraftTombstone | None:
        """Read one authoritative index, or the tombstone of a deleted Craft, without validating unrelated Crafts."""
        if self._has_record(identity):
            with _reading(Resource(kind=ResourceKind.CRAFT_INDEX)):
                return self._read_record(identity)
        return None

    def _has_record(self, identity: str) -> bool:
        """Report whether the Craft has a stored record, rejecting a directory that lost it."""
        prefix = f"{ROOT}{CRAFTS_DIR}/{craft_id(identity)}/"
        with _reading(Resource(kind=ResourceKind.CRAFT_INDEX)):
            entries = self.entries_for(prefix)
            if prefix + CRAFT_INDEX_FILENAME not in entries:
                if any(path.startswith(prefix) for path in entries):
                    raise InvalidDataError(
                        prefix, "Craft directory lacks its authoritative index; recovery is required"
                    )
                return False
            return True

    def _read_record(self, identity: str) -> CraftIndex | CraftTombstone:
        path = f"{ROOT}{CRAFTS_DIR}/{identity}/{CRAFT_INDEX_FILENAME}"
        file = self.read(path, 1_048_576)
        if file.executable:
            raise InvalidDataError(path, "index must not be executable")
        return parse_stored(file.content, self.store, identity, store_identity=self.store_identity)

    def _read_index(self, identity: str) -> CraftIndex:
        path = f"{ROOT}{CRAFTS_DIR}/{identity}/{CRAFT_INDEX_FILENAME}"
        file = self.read(path, 1_048_576)
        if file.executable:
            raise InvalidDataError(path, "index must not be executable")
        return parse_stored_index(file.content, self.store, identity, store_identity=self.store_identity)

    def indices(self) -> dict[str, CraftIndex]:
        """Load authoritative indices and reject orphaned revisions."""
        with _reading(Resource(kind=ResourceKind.CRAFT_INDEX)):
            result = {}
            deleted: set[str] = set()
            entries = self.entries()
            for path in entries:
                if not path.startswith(ROOT + CRAFTS_DIR + "/") or not path.endswith("/" + CRAFT_INDEX_FILENAME):
                    continue
                parts = path.split("/")
                if len(parts) != INDEX_PATH_PARTS:
                    continue
                record = self._read_record(parts[2])
                if isinstance(record, CraftTombstone):
                    deleted.add(record.id)
                    continue
                index = record
                result[index.id] = index
            for path in entries:
                parts = path.split("/")
                if (
                    path.startswith(ROOT + CRAFTS_DIR + "/")
                    and len(parts) >= INDEX_PATH_PARTS
                    and parts[2] not in result
                    and parts[2] not in deleted
                ):
                    raise InvalidDataError(path, "Craft directory lacks its authoritative index; recovery is required")
            return result

    def catalog(self, metadata: Callable[[CraftIndex], VerifiedCraftMetadata] | None = None) -> bytes:
        """Build complete catalog bytes from authoritative indices and verified metadata."""
        read_metadata = self.metadata if metadata is None else metadata
        return catalog_document(
            self.store, {index.id: catalog_summary(index, read_metadata(index)) for index in self.indices().values()}
        )

    def parse_catalog(self, raw: bytes) -> tuple[SearchEntry, ...]:
        """Validate a complete cached catalog against this snapshot's Craft membership."""
        entries = parse_catalog(raw, self.store)
        self.validate_catalog_membership(entry.uri.id for entry in entries)
        return entries

    def validate_catalog_membership(self, identities: Iterable[str]) -> None:
        """Check catalog IDs against the current snapshot's Craft indices and tombstones."""
        expected = {
            path.split("/")[2]
            for path in self.entries()
            if path.startswith(ROOT + CRAFTS_DIR + "/")
            and path.endswith("/" + CRAFT_INDEX_FILENAME)
            and len(path.split("/")) == INDEX_PATH_PARTS
        }
        listed = set(identities)
        if not listed <= expected or any(
            not isinstance(self._read_record(identity), CraftTombstone) for identity in expected - listed
        ):
            raise InvalidDataError("catalog", "projection does not cover this store")

    def _manifest(self, index: CraftIndex, selected: str, *, complete: bool = True) -> tuple[str, File, Manifest]:
        _check_revision(index, selected)
        prefix = revision_root(index.id, selected)
        with _reading(file_resource(CRAFT_MANIFEST_FILENAME)):
            manifest_file = replace(self.read(prefix + CRAFT_MANIFEST_FILENAME, 65536), path=CRAFT_MANIFEST_FILENAME)
            manifest = inspect_manifest(manifest_file, selected)
        if not complete:
            return prefix, manifest_file, manifest
        with _reading(Resource(kind=ResourceKind.REVISION)):
            entries = self.entries_for(prefix)
            listed = {
                path[len(prefix) :]
                for path, entry in entries.items()
                if path.startswith(prefix) and entry != "directory"
            }
            if listed != {*manifest.files, CRAFT_MANIFEST_FILENAME}:
                raise InvalidDataError(prefix, "stored revision is not the complete manifest path set")
            for path, entry in entries.items():
                if path.startswith(prefix) and entry == "directory":
                    relative = path[len(prefix) :]
                    if not any(p.startswith(relative + "/") for p in manifest.files):
                        raise InvalidDataError(path, "empty or unlisted directory")
        return prefix, manifest_file, manifest

    def _read_revision_file(self, prefix: str, path: str, manifest: Manifest) -> File:
        with _reading(file_resource(path)):
            record = manifest.files[path]
            return replace(self.read(prefix + path, record.size, record.size), path=path)

    def revision_file(self, index: CraftIndex, selected: str, path: str) -> File:
        """Verify one published file without reading unrelated payload bytes."""
        if path == CRAFT_INDEX_FILENAME:
            _check_revision(index, selected)
            raise InvalidParameterError(
                "Craft index is outside the immutable revision",
                reason=ErrorReason.NOT_IN_REVISION,
                resource=Resource(kind=ResourceKind.CRAFT_INDEX),
            )
        prefix, manifest_file, manifest = self._manifest(index, selected, complete=False)
        metadata_file = self._read_revision_file(prefix, CRAFT_DOCUMENT_FILENAME, manifest)
        with _reading(file_resource(CRAFT_DOCUMENT_FILENAME)):
            metadata = verify_metadata(metadata_file, manifest).metadata
            if metadata.id != index.id:
                raise InvalidDataError(prefix, "revision ID does not match index")
        if path == CRAFT_MANIFEST_FILENAME:
            return manifest_file
        if path == CRAFT_DOCUMENT_FILENAME:
            return metadata_file
        if path not in manifest.files:
            raise NotFoundError("file is not part of the published revision", resource=Resource(kind=ResourceKind.FILE))
        file = self._read_revision_file(prefix, path, manifest)
        with _reading(file_resource(path)):
            verify_file(file, manifest)
        return file

    def content(self, index: CraftIndex, selected: str) -> VerifiedContent:
        """Verify the manifest and entrypoint without reading assets."""
        prefix, manifest_file, manifest = self._manifest(index, selected, complete=False)
        document = self._read_revision_file(prefix, CRAFT_DOCUMENT_FILENAME, manifest)
        with _reading(file_resource(CRAFT_DOCUMENT_FILENAME)):
            result = verify_content(RevisionFiles((manifest_file, document)), selected)
            if result.metadata.id != index.id:
                raise InvalidDataError(prefix, "revision ID does not match index")
        return result

    def revision(self, index: CraftIndex, selected: str) -> VerifiedRevision:
        """Read and verify a complete published revision from one snapshot."""
        prefix, manifest_file, manifest = self._manifest(index, selected)
        files = [manifest_file]
        files.extend(self._read_revision_file(prefix, path, manifest) for path in manifest.files)
        with _reading(Resource(kind=ResourceKind.REVISION)):
            verified = verify_revision(RevisionFiles(tuple(files)), selected)
            if verified.metadata.id != index.id:
                raise InvalidDataError(
                    CRAFT_DOCUMENT_FILENAME,
                    "revision ID does not match index",
                    resource=file_resource(CRAFT_DOCUMENT_FILENAME),
                )
        return verified

    def metadata(self, index: CraftIndex) -> VerifiedCraftMetadata:
        """Verify frontmatter from the complete Craft document without reading attachments."""
        prefix, _, manifest = self._manifest(index, index.default_revision_digest)
        file = self._read_revision_file(prefix, CRAFT_DOCUMENT_FILENAME, manifest)
        with _reading(file_resource(CRAFT_DOCUMENT_FILENAME)):
            metadata = verify_metadata(file, manifest)
            if metadata.metadata.id != index.id:
                raise InvalidDataError(prefix, "metadata ID does not match index")
        return metadata

    def search_content(self, index: CraftIndex, selected: str) -> PreparedContent:
        """Read manifest-directed files once and publish text after complete verification."""
        prefix, _, manifest = self._manifest(index, selected)
        prepared: list[PreparedFile] = []

        def files() -> Iterator[File]:
            for path, record in sorted(manifest.files.items()):
                file = self._read_revision_file(prefix, path, manifest)
                yield file
                prepared.append(prepare_file(file, record.media_type))

        with _reading(Resource(kind=ResourceKind.REVISION)):
            metadata = verify_revision_files(manifest, files())
            if metadata.id != index.id:
                raise InvalidDataError(
                    CRAFT_DOCUMENT_FILENAME,
                    "revision ID does not match index",
                    resource=file_resource(CRAFT_DOCUMENT_FILENAME),
                )
        return PreparedContent(selected, metadata.id, tuple(prepared))
