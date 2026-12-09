"""Store publication records and lifecycle state independent of storage and transport."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from pydantic import ValidationError

from csp_sdk.errors import DeletedError, OperationError, Resource, ResourceKind
from csp_sdk.model._records import IndexSchema, LifecycleSchema, TombstoneSchema
from csp_sdk.model.documents import canonical_json, dump, load
from csp_sdk.model.errors import CspError, InvalidDataError, about
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, UserUri, exact_store
from csp_sdk.model.spec_version import require_spec_version

CRAFT_INDEX_FILENAME = "craft_index.json"


@dataclass(frozen=True)
class Deprecation:
    """A craft deprecation event with optional replacement information."""

    at: str
    by: UserUri
    reason: str
    replaced_by: tuple[CraftUri, ...] = ()

    def document(self) -> dict:
        """Return lifecycle fields with the replacement address serialized."""
        result: dict[str, object] = {"at": self.at, "by": self.by, "reason": self.reason}
        if self.replaced_by:
            result["replaced_by"] = [str(uri) for uri in self.replaced_by]
        return result


@dataclass(frozen=True)
class Revocation:
    """A revision revocation event with optional replacement information."""

    at: str
    by: UserUri
    reason: str
    replaced_by: tuple[CraftUri, ...] = ()

    def document(self) -> dict:
        """Return lifecycle fields with the replacement address serialized."""
        result: dict[str, object] = {"at": self.at, "by": self.by, "reason": self.reason}
        if self.replaced_by:
            result["replaced_by"] = [str(uri) for uri in self.replaced_by]
        return result


@dataclass(frozen=True)
class Deletion:
    """A permanent deletion event whose reason never restates deleted content."""

    at: str
    by: UserUri
    reason: str | None = None

    def document(self) -> dict:
        """Return lifecycle fields, omitting an absent reason."""
        result = {"at": self.at, "by": self.by}
        if self.reason is not None:
            result["reason"] = self.reason
        return result


@dataclass(frozen=True)
class RevisionPublication:
    """Store-specific publication facts, separate from the craft author history."""

    published_at: str
    by: UserUri
    source: CraftUri | None
    revoked: Revocation | None
    deleted: Deletion | None = None


@dataclass(frozen=True)
class CraftIndex:
    """An immutable view of a store index and its revision publication records."""

    id: str
    default_revision_digest: str
    updated_at: str
    revisions: Mapping[str, RevisionPublication]
    deprecated: Deprecation | None
    raw: bytes

    @property
    def digest(self) -> str:
        """Identify the complete index state independently of JSON formatting."""
        return "sha256:" + hashlib.sha256(canonical_json(self.document())).hexdigest()

    def document(self) -> dict:
        """Return a detached document parsed from the original index bytes."""
        return load(self.raw, CRAFT_INDEX_FILENAME)


@dataclass(frozen=True)
class CraftTombstone:
    """The terminal record that replaces the index of a deleted Craft and reserves its ID."""

    id: str
    updated_at: str
    deleted: Deletion
    raw: bytes

    def document(self) -> dict:
        """Return a detached document parsed from the original tombstone bytes."""
        return load(self.raw, CRAFT_INDEX_FILENAME)


def check_index_successor(previous: CraftIndex, index: CraftIndex) -> None:
    """Reject rollback, conflicting timestamps, or rewritten publication history."""
    if index.updated_at < previous.updated_at:
        raise InvalidDataError("updated_at", "store rolled back the accepted index")
    if index.updated_at == previous.updated_at and dump(index.document()) != dump(previous.document()):
        raise InvalidDataError("updated_at", "different indices share the same timestamp")
    for digest, old in previous.revisions.items():
        new = index.revisions.get(digest)
        if new is None or (old.by, old.published_at, old.source) != (new.by, new.published_at, new.source):
            raise InvalidDataError("revisions", "store removed or rewrote publication history")
        if old.deleted is not None and new.deleted != old.deleted:
            raise InvalidDataError("revisions", "store restored or rewrote a deleted revision")


def check_tombstone_successor(previous: CraftIndex | CraftTombstone, tombstone: CraftTombstone) -> None:
    """Accept a tombstone only after every index it replaces, and only once."""
    if isinstance(previous, CraftTombstone):
        if dump(previous.document()) != dump(tombstone.document()):
            raise InvalidDataError("deleted", "store rewrote a terminal deletion")
        return
    if tombstone.updated_at <= previous.updated_at:
        raise InvalidDataError("updated_at", "deletion must follow the accepted index")


def _replacements(schema: LifecycleSchema) -> tuple[CraftUri, ...]:
    return tuple(CraftUri.parse(uri) for uri in schema.replaced_by or ())


def _reject_self_replacement(
    replacements: tuple[CraftUri, ...],
    store: StoreUri,
    craft_id: str,
    digest: str | None,
    store_identity: StoreIdentity,
) -> None:
    for uri in replacements:
        if uri.id != craft_id or (digest is not None and uri.digest != digest):
            continue
        try:
            same_store = store_identity(uri.store) == store_identity(store)
        except (CspError, OperationError):
            continue
        if same_store:
            raise InvalidDataError(f"{CRAFT_INDEX_FILENAME}:replaced_by", "replacement must not name itself")


def _deprecation(schema: LifecycleSchema | None) -> Deprecation | None:
    if schema is None:
        return None
    return Deprecation(schema.at, schema.by, schema.reason, _replacements(schema))


def _revocation(schema: LifecycleSchema | None) -> Revocation | None:
    if schema is None:
        return None
    return Revocation(schema.at, schema.by, schema.reason, _replacements(schema))


@about(ResourceKind.CRAFT_INDEX)
def parse_index(
    raw: bytes, store: StoreUri, expected_id: str, *, store_identity: StoreIdentity = exact_store
) -> CraftIndex:
    """Validate an index against the requested store and craft identity."""
    data = load(raw, CRAFT_INDEX_FILENAME)
    require_spec_version(data, CRAFT_INDEX_FILENAME)
    try:
        schema = IndexSchema.model_validate(data)
    except ValidationError as exc:
        raise InvalidDataError(CRAFT_INDEX_FILENAME, str(exc)) from exc
    if schema.id != expected_id:
        raise InvalidDataError(f"{CRAFT_INDEX_FILENAME}:id", "index ID does not match requested ID")
    publications = {}
    for digest, record in schema.revisions.items():
        source = CraftUri.parse(record.source) if record.source else None
        try:
            same_store = source is not None and store_identity(source.store) == store_identity(store)
        except (CspError, OperationError) as exc:
            raise InvalidDataError(f"{CRAFT_INDEX_FILENAME}:source", "source store location is invalid") from exc
        if source and (source.id != expected_id or same_store):
            raise InvalidDataError(f"{CRAFT_INDEX_FILENAME}:source", "source must have the same ID in another store")
        revoked = _revocation(record.revoked)
        if revoked is not None:
            _reject_self_replacement(revoked.replaced_by, store, expected_id, digest, store_identity)
        deleted = (
            None if record.deleted is None else Deletion(record.deleted.at, record.deleted.by, record.deleted.reason)
        )
        publications[digest] = RevisionPublication(record.published_at, record.by, source, revoked, deleted)
    deprecated = _deprecation(schema.deprecated)
    if deprecated is not None:
        _reject_self_replacement(deprecated.replaced_by, store, expected_id, None, store_identity)
    return CraftIndex(
        schema.id,
        schema.default_revision_digest,
        schema.updated_at,
        MappingProxyType(publications),
        deprecated,
        raw,
    )


@about(ResourceKind.CRAFT_INDEX)
def parse_tombstone(raw: bytes, expected_id: str) -> CraftTombstone:
    """Validate a deleted Craft's tombstone against the requested identity."""
    data = load(raw, CRAFT_INDEX_FILENAME)
    require_spec_version(data, CRAFT_INDEX_FILENAME)
    try:
        schema = TombstoneSchema.model_validate(data)
    except ValidationError as exc:
        raise InvalidDataError(CRAFT_INDEX_FILENAME, str(exc)) from exc
    if schema.id != expected_id:
        raise InvalidDataError(f"{CRAFT_INDEX_FILENAME}:id", "tombstone ID does not match requested ID")
    deleted = Deletion(schema.deleted.at, schema.deleted.by, schema.deleted.reason)
    return CraftTombstone(schema.id, schema.updated_at, deleted, raw)


def encode_tombstone(document: dict) -> CraftTombstone:
    """Serialize a tombstone document and validate it."""
    return parse_tombstone(dump(document), document["id"])


def parse_stored(
    raw: bytes, store: StoreUri, expected_id: str, *, store_identity: StoreIdentity = exact_store
) -> CraftIndex | CraftTombstone:
    """Read the authoritative record stored at a Craft's index path."""
    data = load(raw, CRAFT_INDEX_FILENAME)
    if "deleted" in data:
        return parse_tombstone(raw, expected_id)
    return parse_index(raw, store, expected_id, store_identity=store_identity)


def parse_stored_index(
    raw: bytes, store: StoreUri, expected_id: str, *, store_identity: StoreIdentity = exact_store
) -> CraftIndex:
    """Read a stored index, failing with Deleted when the Craft was deleted."""
    record = parse_stored(raw, store, expected_id, store_identity=store_identity)
    if isinstance(record, CraftTombstone):
        raise DeletedError("Craft was deleted", resource=Resource(kind=ResourceKind.CRAFT))
    return record


def encode_index(document: dict, store: StoreUri, *, store_identity: StoreIdentity = exact_store) -> CraftIndex:
    """Serialize an index document and validate it in its destination store."""
    return parse_index(dump(document), store, document["id"], store_identity=store_identity)
