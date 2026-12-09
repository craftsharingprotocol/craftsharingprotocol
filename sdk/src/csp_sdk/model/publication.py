"""Pure publication transitions independent of storage and transport."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from csp_sdk.errors import DeletedError, Resource, ResourceKind, RevokedError
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, exact_store
from csp_sdk.model.index import (
    CraftIndex,
    CraftTombstone,
    Deletion,
    Deprecation,
    RevisionPublication,
    Revocation,
    encode_index,
    encode_tombstone,
)
from csp_sdk.model.metadata import check_history
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    RevisionFiles,
    VerifiedCraftMetadata,
    VerifiedRevision,
    digest,
    verify_revision,
)
from csp_sdk.version import CSP_SPEC_VERSION


def select_fetch_revision(index: CraftIndex, uri: CraftUri) -> str:
    """Select a revision for fetch, rejecting a revoked default on an unpinned request."""
    if uri.digest is not None:
        return uri.digest
    selected = index.default_revision_digest
    if index.revisions[selected].revoked is not None:
        raise RevokedError(
            "default revision is revoked",
            default_revision_digest=selected,
            resource=Resource(kind=ResourceKind.REVISION),
        )
    return selected


def reject_deleted_revision(index: CraftIndex, digest: str) -> None:
    """Fail with Deleted when the index records the revision as deleted."""
    record = index.revisions.get(digest)
    if record is not None and record.deleted is not None:
        raise DeletedError("revision was deleted", resource=Resource(kind=ResourceKind.REVISION))


def utc_timestamp(now: datetime) -> str:
    """Format *now* as a protocol timestamp: UTC, millisecond precision, ``Z`` suffix."""
    return now.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def index_timestamp(now: datetime, previous: str | None) -> str:
    """Assign a UTC millisecond timestamp strictly newer than the last index state."""
    stamp = now.astimezone(UTC)
    if previous is not None:
        stamp = max(
            stamp,
            datetime.strptime(previous, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC) + timedelta(milliseconds=1),
        )
    return utc_timestamp(stamp)


def prepare_revision(files: RevisionFiles, identity: str) -> VerifiedRevision:
    """Verify submitted bytes and bind their metadata to the intended Craft."""
    revision = verify_revision(files, digest(files.get(CRAFT_MANIFEST_FILENAME).content))
    if revision.metadata.id != identity:
        raise InvalidDataError(f"{CRAFT_DOCUMENT_FILENAME}:id", "input identity differs from destination")
    return revision


def select_revision(  # noqa: PLR0913  # Scheme equality is independent of revision transition inputs.
    store: StoreUri,
    existing: CraftIndex | None,
    revision: VerifiedRevision,
    publication: RevisionPublication,
    previous: VerifiedCraftMetadata | None = None,
    *,
    store_identity: StoreIdentity = exact_store,
) -> CraftIndex:
    """Derive an index while retaining publication history and lifecycle state."""
    if publication.revoked is not None:
        raise InvalidDataError("revoked", "publication cannot introduce revocation")
    data: dict = (
        {"csp_spec": CSP_SPEC_VERSION, "id": revision.metadata.id, "revisions": {}}
        if existing is None
        else existing.document()
    )
    if existing is not None:
        reject_deleted_revision(existing, revision.digest)
        if (
            existing.id != revision.metadata.id
            or previous is None
            or previous.digest != existing.default_revision_digest
            or previous.metadata.id != existing.id
        ):
            raise InvalidDataError(
                "default_revision_digest", "previous revision does not match the authoritative index"
            )
        if publication.published_at <= existing.updated_at:
            raise InvalidDataError("updated_at", "publication must advance the index timestamp")
        if ("intention" in previous.metadata.kinds) != ("intention" in revision.metadata.kinds):
            raise InvalidDataError("kinds", "an intention and its answer require different IDs")
        if revision.digest not in existing.revisions:
            check_history(previous.metadata, revision.metadata, previous.digest)
    if revision.digest not in data["revisions"]:
        record = {"published_at": publication.published_at, "by": publication.by}
        if publication.source is not None:
            record["source"] = str(publication.source)
        data["revisions"][revision.digest] = record
    data.update({"default_revision_digest": revision.digest, "updated_at": publication.published_at})
    return encode_index(data, store, store_identity=store_identity)


def check_first_publication(
    store: StoreUri,
    index: CraftIndex,
    revision: VerifiedRevision,
    source: CraftUri | None = None,
) -> None:
    """Require the index to describe only the requested publication, backend-owned times, and later lifecycle state.

    An identical retried publication returns the current index, which may since carry deprecation or revocation.
    """
    record = index.revisions.get(revision.digest)
    if record is None or not first_publication_holds(index, revision, record.by, source):
        raise InvalidDataError("index", "publication does not select the submitted first revision")
    expected = select_revision(store, None, revision, RevisionPublication(record.published_at, record.by, source, None))
    retained = MappingProxyType({revision.digest: replace(expected.revisions[revision.digest], revoked=record.revoked)})
    if (
        replace(expected, updated_at=index.updated_at, deprecated=index.deprecated, revisions=retained, raw=index.raw)
        != index
    ):
        raise InvalidDataError("index", "publication differs from the submitted first revision")


def delete_craft(index: CraftIndex, deletion: Deletion) -> CraftTombstone:
    """Replace an index with the terminal tombstone that reserves only its ID."""
    if deletion.at <= index.updated_at:
        raise InvalidDataError("updated_at", "deletion requires a newer timestamp")
    data = {"csp_spec": CSP_SPEC_VERSION, "id": index.id, "updated_at": deletion.at, "deleted": deletion.document()}
    return encode_tombstone(data)


def set_lifecycle(
    index: CraftIndex,
    uri: CraftUri,
    state: Deprecation | Revocation | None,
    stamp: str,
    *,
    store_identity: StoreIdentity = exact_store,
) -> CraftIndex:
    """Change only the addressed lifecycle record and index timestamp."""
    if uri.id != index.id or stamp <= index.updated_at:
        raise InvalidDataError("index", "lifecycle change requires the same identity and a newer timestamp")
    expected_type = Revocation if uri.digest is not None else Deprecation
    if state is not None and not isinstance(state, expected_type):
        raise InvalidDataError("lifecycle", "lifecycle type differs from the addressed resource")
    data = index.document()
    target, field = data, "deprecated"
    if uri.digest is not None:
        if uri.digest not in index.revisions:
            raise InvalidDataError("revisions", "revision is not published")
        reject_deleted_revision(index, uri.digest)
        target, field = data["revisions"][uri.digest], "revoked"
    if state is None:
        target.pop(field, None)
    else:
        target[field] = state.document()
    data["updated_at"] = stamp
    return encode_index(data, uri.store, store_identity=store_identity)


def delete_revision(
    index: CraftIndex, uri: CraftUri, deletion: Deletion, *, store_identity: StoreIdentity = exact_store
) -> CraftIndex:
    """Mark one non-default revision deleted, dropping its revocation and keeping its publication record."""
    if uri.id != index.id or uri.digest is None or deletion.at <= index.updated_at:
        raise InvalidDataError("index", "revision deletion requires a pinned revision and a newer timestamp")
    if uri.digest not in index.revisions:
        raise InvalidDataError("revisions", "revision is not published")
    reject_deleted_revision(index, uri.digest)
    if uri.digest == index.default_revision_digest:
        raise InvalidDataError("default_revision_digest", "the default revision cannot be deleted")
    data = index.document()
    record = data["revisions"][uri.digest]
    record.pop("revoked", None)
    record["deleted"] = deletion.document()
    data["updated_at"] = deletion.at
    return encode_index(data, uri.store, store_identity=store_identity)


def first_publication_holds(
    index: CraftIndex | None,
    revision: VerifiedRevision,
    by: str,
    source: CraftUri | None = None,
) -> bool:
    """Report whether the index already records exactly this first publication, apart from assigned times."""
    if index is None or set(index.revisions) != {revision.digest} or index.default_revision_digest != revision.digest:
        return False
    record = index.revisions[revision.digest]
    return record.by == by and record.source == source and record.deleted is None


def selection_holds(index: CraftIndex | None, revision: VerifiedRevision) -> bool:
    """Report whether the revision is already selected."""
    return index is not None and index.default_revision_digest == revision.digest


def lifecycle_holds(index: CraftIndex, uri: CraftUri, requested: dict | None) -> bool:
    """Report whether the addressed deprecation or revocation already equals *requested* apart from ``at``.

    *requested* holds the caller-supplied lifecycle fields, or ``None`` to clear the state.
    """
    if uri.digest is None:
        actual: Deprecation | Revocation | None = index.deprecated
    else:
        record = index.revisions.get(uri.digest)
        if record is None or record.deleted is not None:
            return False
        actual = record.revoked
    if actual is None or requested is None:
        return actual is None and requested is None
    return {
        key: value for key, value in actual.document().items() if key != "at" and (key != "by" or "by" in requested)
    } == requested


def revision_deleted(index: CraftIndex, uri: CraftUri) -> bool:
    """Report whether the index already records the pinned revision as deleted."""
    record = index.revisions.get(uri.digest) if uri.digest is not None else None
    return record is not None and record.deleted is not None
