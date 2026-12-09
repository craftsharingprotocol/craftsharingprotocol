"""Complete immutable Craft verification in the order required by data-model section 9.2."""

import hashlib
import mimetypes
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType

from pydantic import ValidationError

from csp_sdk.errors import Resource, ResourceKind
from csp_sdk.model._metadata import MAX_METADATA_BYTES
from csp_sdk.model._records import ManifestSchema, file_path
from csp_sdk.model.audience import Audience
from csp_sdk.model.craft_document import (
    CRAFT_DOCUMENT_FILENAME,
    complete_craft_document,
    encode_craft_document,
    split_craft_document,
)
from csp_sdk.model.documents import MAX_FILE_BYTES, canonical_json, load
from csp_sdk.model.errors import (
    IntegrityError,
    InvalidDataError,
    PublicationPolicyError,
    UnsupportedSpecVersionError,
    about,
)
from csp_sdk.model.index import CraftIndex
from csp_sdk.model.metadata import CraftMetadata, parse_metadata
from csp_sdk.model.preferences import check_preference_tokens
from csp_sdk.model.spec_version import require_spec_version
from csp_sdk.version import CSP_SPEC_VERSION

CRAFT_MANIFEST_FILENAME = "craft_manifest.json"
MAX_MANIFEST_BYTES = 65536
MAX_BUNDLE_BYTES = 33554432


@dataclass(frozen=True)
class File:
    """A bundle entry supplied as bytes, without filesystem access."""

    path: str
    content: bytes
    executable: bool = False


@dataclass(frozen=True)
class RevisionFiles:
    """Files supplied for one Craft revision, awaiting integrity verification."""

    files: tuple[File, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "files", tuple(self.files))

    def get(self, path: str) -> File:
        """Return the exact path or raise IntegrityError for a missing entry."""
        for file in self.files:
            if file.path == path:
                return file
        raise IntegrityError(path, "required file is missing", code="missing_file")


@dataclass(frozen=True)
class VerifiedCraftMetadata:
    """Metadata bound to a verified manifest, without asserting payload completeness."""

    digest: str
    metadata: CraftMetadata


@dataclass(frozen=True)
class VerifiedContent:
    """A verified entrypoint and requested files, without asserting completeness."""

    digest: str
    files: RevisionFiles
    metadata: CraftMetadata


@dataclass(frozen=True)
class VerifiedRevision(VerifiedContent):
    """A complete bundle whose integrity and metadata have been verified."""


@dataclass(frozen=True)
class FileRecord:
    """Expected content properties of an original published file."""

    sha256: str
    size: int
    media_type: str
    executable: bool


@dataclass(frozen=True)
class Manifest:
    """A selected revision digest and its immutable file inventory."""

    digest: str
    files: Mapping[str, FileRecord]

    def changed_paths(self, previous: "Manifest") -> tuple[str, ...]:
        """List every added, removed, or changed file, including metadata and modes."""
        return tuple(
            path
            for path in sorted(self.files.keys() | previous.files.keys())
            if self.files.get(path) != previous.files.get(path)
        )

    def document(self) -> dict:
        """Return the manifest document without preserving original serialization."""
        records = {path: asdict(file) for path, file in self.files.items()}
        document = records.pop(CRAFT_DOCUMENT_FILENAME)
        result: dict[str, object] = {
            "csp_spec": CSP_SPEC_VERSION,
            "craft_document": {"sha256": document["sha256"], "size": document["size"]},
        }
        if records:
            result["assets"] = records
        return result


@dataclass(frozen=True)
class CraftContent:
    """Backend-verified projections and exact files explicitly requested by a consumer."""

    manifest: Manifest
    metadata: CraftMetadata
    text: str
    files: RevisionFiles = RevisionFiles(())

    @property
    def digest(self) -> str:
        """Identify the original published revision."""
        return self.manifest.digest

    def materialize(self) -> RevisionFiles:
        """Encode canonical control files and include the requested asset bytes."""
        files = {
            CRAFT_MANIFEST_FILENAME: File(CRAFT_MANIFEST_FILENAME, canonical_json(self.manifest.document())),
            CRAFT_DOCUMENT_FILENAME: File(
                CRAFT_DOCUMENT_FILENAME, encode_craft_document(self.metadata.document(), self.text)
            ),
        }
        files.update((file.path, file) for file in self.files.files)
        return RevisionFiles(tuple(files.values()))


def parse_content(manifest: Manifest, metadata: bytes, text: str, *, yaml_document: bool = True) -> CraftContent:
    """Validate metadata and body against the manifest's file inventory."""
    parsed = _verify_frontmatter(metadata, manifest, yaml_document=yaml_document)
    try:
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE_BYTES:
            raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "invalid Markdown body or body exceeds size limit")
    except UnicodeError as exc:
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "invalid UTF-8 body") from exc
    with about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME):
        check_preference_tokens(text, (entry["key"] for entry in parsed.document().get("preferences", [])))
    return CraftContent(manifest, parsed, text)


def digest(raw: bytes) -> str:
    """Return a SHA-256 digest of the original bytes with its algorithm prefix."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def build_revision(files: RevisionFiles, *, media_types: Mapping[str, str]) -> VerifiedRevision:
    """Create and verify a new Craft manifest from exact file bytes and declared media types.

    Supply immutable files without a manifest. Existing bundles must be verified
    with their expected digest instead of rebuilt.
    """
    check_paths([CRAFT_MANIFEST_FILENAME, *(file.path for file in files.files)])
    if set(media_types) != {file.path for file in files.files}:
        raise InvalidDataError("media-types", "must declare exactly one media type for each input file")
    records = {}
    for file in files.files:
        if type(file.content) is not bytes or type(file.executable) is not bool:
            raise InvalidDataError(file.path, "expected bytes and a boolean executable state")
        records[file.path] = FileRecord(
            hashlib.sha256(file.content).hexdigest(), len(file.content), media_types[file.path], file.executable
        )
    _manifest_profile(records)
    raw = canonical_json(Manifest("", records).document())
    bundle = RevisionFiles((*files.files, File(CRAFT_MANIFEST_FILENAME, raw)))
    return verify_revision(bundle, digest(raw))


def build_authored_revision(files: RevisionFiles, *, media_types: Mapping[str, str] | None = None) -> VerifiedRevision:
    """Canonicalize an authored Craft and build its manifest, inferring undeclared media types.

    Declared types take precedence. Otherwise CRAFT.md uses text/markdown, other
    paths use mimetypes, and unknown types use application/octet-stream.
    """
    declared = media_types or {}
    document = files.get(CRAFT_DOCUMENT_FILENAME)
    with about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME):
        header, body, _ = split_craft_document(document.content)
        fields = load(header, CRAFT_DOCUMENT_FILENAME, yaml_document=True, limit=MAX_METADATA_BYTES)
        canonical = encode_craft_document(fields, body)
    return build_revision(
        RevisionFiles(
            tuple(
                File(file.path, canonical, file.executable) if file.path == CRAFT_DOCUMENT_FILENAME else file
                for file in files.files
            )
        ),
        media_types={
            file.path: declared.get(file.path)
            or (
                "text/markdown"
                if file.path == CRAFT_DOCUMENT_FILENAME
                else mimetypes.guess_type(file.path)[0] or "application/octet-stream"
            )
            for file in files.files
        },
    )


def complete_authored_revision(
    files: RevisionFiles, *, identity: str, by: str, at: str, environment: Mapping[str, str]
) -> VerifiedRevision:
    """Complete an initial authored Craft with caller-supplied identity and provenance.

    The input must not contain a manifest. Supporting bytes and executable flags
    are preserved. The caller supplies the client environment, actor and time.
    """
    if any(file.path == CRAFT_MANIFEST_FILENAME for file in files.files):
        raise InvalidDataError(CRAFT_MANIFEST_FILENAME, f"expected authored files without {CRAFT_MANIFEST_FILENAME}")
    document = complete_craft_document(
        files.get(CRAFT_DOCUMENT_FILENAME).content, identity=identity, by=by, at=at, environment=environment
    )
    return build_authored_revision(
        RevisionFiles(
            tuple(
                File(file.path, document, file.executable) if file.path == CRAFT_DOCUMENT_FILENAME else file
                for file in files.files
            )
        )
    )


def check_path(path: str) -> None:
    """Reject traversal, control characters, and noncanonical bundle paths."""
    file_path(path)


def file_resource(path: str) -> Resource:
    """Name one revision file as the manifest, the Craft document, or a payload file."""
    if path == CRAFT_MANIFEST_FILENAME:
        return Resource(kind=ResourceKind.CRAFT_MANIFEST, path=path)
    if path == CRAFT_DOCUMENT_FILENAME:
        return Resource(kind=ResourceKind.CRAFT_METADATA, path=path)
    return Resource(kind=ResourceKind.FILE, path=path)


def check_paths(paths: list[str]) -> None:
    """Reject unsafe paths, case-fold collisions, and file-directory conflicts."""
    folded = set()
    for path in paths:
        check_path(path)
        key = path.casefold()
        if key in folded:
            raise InvalidDataError(path, "duplicate or case-fold collision")
        folded.add(key)
    for key in folded:
        parts = key.split("/")
        if any("/".join(parts[:i]) in folded for i in range(1, len(parts))):
            raise InvalidDataError(key, "a file cannot also be a directory")


def _manifest_profile(files: Mapping[str, FileRecord]) -> None:
    if CRAFT_DOCUMENT_FILENAME not in files:
        raise InvalidDataError(CRAFT_MANIFEST_FILENAME, f"must include {CRAFT_DOCUMENT_FILENAME}")
    for path in files:
        if path != CRAFT_DOCUMENT_FILENAME and "/" not in path:
            raise InvalidDataError(path, "assets must be inside folders")
    if sum(file.size for file in files.values()) > MAX_BUNDLE_BYTES:
        raise InvalidDataError(CRAFT_MANIFEST_FILENAME, "total file size exceeds 33554432 bytes")
    entry = files[CRAFT_DOCUMENT_FILENAME]
    if entry.executable or entry.media_type != "text/markdown":
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "Craft document must be non-executable text/markdown")


def _check_manifest_digest(raw: bytes, expected_digest: str) -> None:
    if digest(raw) != expected_digest:
        raise IntegrityError(
            CRAFT_MANIFEST_FILENAME, "manifest digest does not match selected revision", code="manifest_digest_mismatch"
        )


@about(ResourceKind.CRAFT_MANIFEST, CRAFT_MANIFEST_FILENAME)
def parse_manifest(raw: bytes, selected: str) -> Manifest:
    """Validate file declarations and limits without asserting the serialization's digest."""
    data = load(raw, CRAFT_MANIFEST_FILENAME, limit=MAX_MANIFEST_BYTES)
    require_spec_version(data, CRAFT_MANIFEST_FILENAME)
    try:
        manifest = ManifestSchema.model_validate(data)
    except ValidationError as exc:
        raise InvalidDataError(CRAFT_MANIFEST_FILENAME, str(exc)) from exc
    check_paths([*manifest.assets, CRAFT_MANIFEST_FILENAME, CRAFT_DOCUMENT_FILENAME])
    records = {path: FileRecord(f.sha256, f.size, f.media_type, f.executable) for path, f in manifest.assets.items()}
    document = manifest.craft_document
    records[CRAFT_DOCUMENT_FILENAME] = FileRecord(document.sha256, document.size, "text/markdown", executable=False)
    _manifest_profile(records)
    return Manifest(selected, MappingProxyType(records))


@about(ResourceKind.CRAFT_MANIFEST, CRAFT_MANIFEST_FILENAME)
def inspect_manifest(manifest_file: File, expected_digest: str) -> Manifest:
    """Verify original manifest bytes, file declarations, and size limits."""
    if (
        manifest_file.path != CRAFT_MANIFEST_FILENAME
        or type(manifest_file.content) is not bytes
        or manifest_file.executable is not False
    ):
        raise InvalidDataError(CRAFT_MANIFEST_FILENAME, "expected a non-executable manifest file containing bytes")
    try:
        manifest = parse_manifest(manifest_file.content, expected_digest)
    except UnsupportedSpecVersionError:
        _check_manifest_digest(manifest_file.content, expected_digest)
        raise
    _check_manifest_digest(manifest_file.content, expected_digest)
    return manifest


def verify_file(file: File, manifest: Manifest) -> None:
    """Require the supplied bytes and executable flag to match the manifest."""
    record = manifest.files.get(file.path)
    if (
        record is None
        or type(file.content) is not bytes
        or type(file.executable) is not bool
        or len(file.content) != record.size
        or file.executable != record.executable
        or hashlib.sha256(file.content).hexdigest() != record.sha256
    ):
        raise IntegrityError(
            file.path,
            "file membership, size, hash or executable state does not match manifest",
            code="file_mismatch",
            resource=file_resource(file.path) if record is not None else Resource(kind=ResourceKind.FILE),
        )


@about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME)
def verify_metadata(file: File, manifest: Manifest) -> VerifiedCraftMetadata:
    """Verify frontmatter from the complete entrypoint without asserting supporting-file completeness."""
    if file.path != CRAFT_DOCUMENT_FILENAME:
        raise InvalidDataError(file.path, f"expected {CRAFT_DOCUMENT_FILENAME}")
    verify_file(file, manifest)
    header, _, _ = split_craft_document(file.content)
    return VerifiedCraftMetadata(manifest.digest, _verify_frontmatter(header, manifest))


@about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME)
def _verify_frontmatter(header: bytes, manifest: Manifest, *, yaml_document: bool = True) -> CraftMetadata:
    metadata = parse_metadata(header, yaml_document=yaml_document)
    for evidence in metadata.document().get("evidence", []):
        for reference in evidence.get("references", []):
            if reference["type"] == "file" and reference["value"] not in manifest.files:
                raise InvalidDataError("evidence.references", "must name a listed asset")
    return metadata


@about(ResourceKind.REVISION)
def verify_revision(files: RevisionFiles, expected_digest: str) -> VerifiedRevision:
    """Verify exact membership, file bytes, frontmatter, and the native body format."""
    manifest = inspect_manifest(files.get(CRAFT_MANIFEST_FILENAME), expected_digest)
    check_paths([file.path for file in files.files])
    if {file.path for file in files.files} != {*manifest.files, CRAFT_MANIFEST_FILENAME}:
        raise IntegrityError(
            CRAFT_MANIFEST_FILENAME, "complete path set must match manifest exactly", code="membership_mismatch"
        )
    metadata = verify_revision_files(manifest, (file for file in files.files if file.path != CRAFT_MANIFEST_FILENAME))
    return VerifiedRevision(expected_digest, files, metadata)


@about(ResourceKind.REVISION)
def verify_content(files: RevisionFiles, expected_digest: str) -> VerifiedContent:
    """Verify the entrypoint and supplied assets against one pinned manifest."""
    manifest = inspect_manifest(files.get(CRAFT_MANIFEST_FILENAME), expected_digest)
    check_paths([file.path for file in files.files])
    if any(file.path not in {*manifest.files, CRAFT_MANIFEST_FILENAME} for file in files.files):
        raise IntegrityError(CRAFT_MANIFEST_FILENAME, "file set contains unlisted paths", code="membership_mismatch")
    for file in files.files:
        if file.path != CRAFT_MANIFEST_FILENAME:
            verify_file(file, manifest)
    metadata = _verify_document(files.get(CRAFT_DOCUMENT_FILENAME), manifest)
    return VerifiedContent(expected_digest, files, metadata)


@about(ResourceKind.REVISION)
def verify_revision_files(manifest: Manifest, files: Iterable[File]) -> CraftMetadata:
    """Verify every listed file before interpreting the retained Craft document."""
    document: File | None = None
    seen: set[str] = set()
    for file in files:
        if file.path in seen:
            raise InvalidDataError(file.path, "duplicate file", resource=file_resource(file.path))
        verify_file(file, manifest)
        seen.add(file.path)
        if file.path == CRAFT_DOCUMENT_FILENAME:
            document = file
    if seen != set(manifest.files):
        raise IntegrityError(
            CRAFT_MANIFEST_FILENAME, "complete path set must match manifest exactly", code="membership_mismatch"
        )
    if document is None:
        raise IntegrityError(
            CRAFT_DOCUMENT_FILENAME,
            "required file is missing",
            code="missing_file",
            resource=file_resource(CRAFT_DOCUMENT_FILENAME),
        )
    return _verify_document(document, manifest)


@about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME)
def _verify_document(document: File, manifest: Manifest) -> CraftMetadata:
    header, body, _ = split_craft_document(document.content)
    return parse_content(manifest, header, body).metadata


def reconstruct_revision_files(content: CraftContent) -> RevisionFiles:
    """Reconstruct the two canonical documents and verify them against the revision digest."""
    manifest = File(CRAFT_MANIFEST_FILENAME, canonical_json(content.manifest.document()))
    if digest(manifest.content) != content.digest:
        raise IntegrityError(
            CRAFT_MANIFEST_FILENAME,
            "manifest projection differs from the revision digest",
            code="manifest_digest_mismatch",
            resource=file_resource(CRAFT_MANIFEST_FILENAME),
        )
    document = File(CRAFT_DOCUMENT_FILENAME, encode_craft_document(content.metadata.document(), content.text))
    verify_file(document, content.manifest)
    return RevisionFiles((manifest, document))


@about(ResourceKind.CRAFT_MANIFEST, CRAFT_MANIFEST_FILENAME)
def check_manifest_serialization(revision: VerifiedRevision) -> None:
    """Require the canonical encoding before publishing a new revision."""
    raw = revision.files.get(CRAFT_MANIFEST_FILENAME).content
    document = load(raw, CRAFT_MANIFEST_FILENAME, limit=MAX_MANIFEST_BYTES)
    if raw != canonical_json(document):
        raise InvalidDataError(CRAFT_MANIFEST_FILENAME, "newly published manifests must use RFC 8785 JSON")


@about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME)
def check_craft_document_serialization(revision: VerifiedRevision) -> None:
    """Require canonical frontmatter before publishing a new revision."""
    raw = revision.files.get(CRAFT_DOCUMENT_FILENAME).content
    _, body, _ = split_craft_document(raw)
    if raw != encode_craft_document(revision.metadata.document(), body):
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "newly published Craft frontmatter must use canonical YAML")


@about(ResourceKind.CRAFT_METADATA, CRAFT_DOCUMENT_FILENAME)
def check_publication(revision: VerifiedRevision, *, audience: Audience | None) -> None:
    """Reject detectable local fields. Caller still owns content review and sanitization."""
    data = revision.metadata.document()
    for file in revision.files.files:
        if file.path.rsplit("/", 1)[-1] == "preferences.yml":
            raise PublicationPolicyError(
                file.path,
                "resolved preferences must not be published",
                code="local_data",
                resource=file_resource(file.path),
            )
    if "sources" in data.get("effort", {}):
        raise PublicationPolicyError(
            "effort.sources", "local measurement sources must not be published", code="local_data"
        )
    entries = [(f"evidence[{i}].allowed_audience", entry) for i, entry in enumerate(data.get("evidence", []))]
    entries.extend((f"extensions.{key}.allowed_audience", entry) for key, entry in data.get("extensions", {}).items())
    for path, entry in entries:
        if not _reaches(entry, audience=audience):
            raise PublicationPolicyError(
                path, "bundle must be sanitized for the destination audience", code="audience_mismatch"
            )


def filter_for_destination(fields: Mapping, *, audience: Audience | None) -> dict:
    """Return a copy of *fields* without the evidence and extension entries the destination may not receive.

    *fields* is a parsed ``CRAFT.md`` frontmatter mapping. Remaining entries keep their order,
    and ``evidence`` is omitted when no entry remains. Other content still needs review.
    """
    result = dict(fields)
    if "evidence" in result:
        evidence = [entry for entry in result["evidence"] if _reaches(entry, audience=audience)]
        if evidence:
            result["evidence"] = evidence
        else:
            del result["evidence"]
    if "extensions" in result:
        result["extensions"] = {
            key: entry for key, entry in result["extensions"].items() if _reaches(entry, audience=audience)
        }
    return result


def _reaches(entry: Mapping, *, audience: Audience | None) -> bool:
    """Apply explicit scope intent without inferring recipient membership."""
    allowed = entry.get("allowed_audience")
    if not isinstance(allowed, Mapping):
        return False
    return allowed.get("scope") == "public" or (
        audience is not None and audience.scope in {"personal", allowed.get("scope")}
    )


def catalog_index_fields(index: CraftIndex) -> dict:
    """Project authoritative publication and lifecycle fields into a catalog summary."""
    result: dict[str, object] = {
        "default_revision_digest": index.default_revision_digest,
        "default_revision_revoked": index.revisions[index.default_revision_digest].revoked is not None,
        "updated_at": index.updated_at,
    }
    if index.deprecated:
        result["deprecated"] = index.deprecated.document()
    return result


@about(ResourceKind.REVISION)
def catalog_summary(index: CraftIndex, revision: VerifiedCraftMetadata | VerifiedRevision) -> dict:
    """Project a verified default revision and index into a catalog summary."""
    metadata = revision.metadata
    if metadata.id != index.id or revision.digest != index.default_revision_digest:
        raise InvalidDataError("catalog", "revision and index do not agree")
    data = metadata.document()
    result = {
        **catalog_index_fields(index),
        "default_revision_name": metadata.name,
        "description": metadata.description,
        "authors": list(metadata.authors),
        "kinds": list(metadata.kinds),
    }
    for key in ("tags", "applicability_contexts", "exclusion_contexts"):
        if key in data:
            result[key] = data[key]
    return result


def catalog_entry(store: str, index: CraftIndex, revision: VerifiedCraftMetadata | VerifiedRevision) -> dict:
    """Project a verified default revision and index into a catalog summary with its `id` and unpinned `uri`."""
    return {"id": index.id, "uri": f"{store}#{index.id}", **catalog_summary(index, revision)}
