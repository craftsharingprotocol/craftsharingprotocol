"""Reusable publication checks over verified revisions and caller-supplied storage."""

from collections.abc import Callable
from dataclasses import dataclass

from csp_sdk.backend import DeletionChange, LifecycleChange, LifecycleClear
from csp_sdk.backend.model_errors import stored_data, submission
from csp_sdk.backend.operations import Fetch
from csp_sdk.backend.validation import validate_fetch_result
from csp_sdk.errors import (
    AlreadyExistsError,
    DeletedError,
    ErrorReason,
    InvalidParameterError,
    NotFoundError,
    PermissionDeniedError,
    PreconditionFailedError,
    Resource,
    ResourceKind,
    UnauthenticatedError,
    UnavailableError,
    UnsupportedSchemeError,
)
from csp_sdk.model import (
    CraftIndex,
    CraftTombstone,
    CraftUri,
    Deletion,
    Deprecation,
    RevisionPublication,
    Revocation,
    check_history,
)
from csp_sdk.model.audience import Audience
from csp_sdk.model.identity import StoreIdentity, UserUri, exact_store
from csp_sdk.model.publication import (
    delete_craft,
    delete_revision,
    first_publication_holds,
    lifecycle_holds,
    prepare_revision,
    reject_deleted_revision,
    revision_deleted,
    select_revision,
    selection_holds,
    set_lifecycle,
)
from csp_sdk.model.revision import (
    RevisionFiles,
    VerifiedCraftMetadata,
    VerifiedRevision,
    check_craft_document_serialization,
    check_manifest_serialization,
    check_publication,
)


def check_precondition(existing: CraftIndex | None, expected: str | None) -> None:
    """Require a new identity for publish or the reviewed current index for a change."""
    if expected is None and existing is not None:
        raise AlreadyExistsError("Craft ID is already published")
    if expected is not None and existing is None:
        raise NotFoundError("Craft is not published", resource=Resource(kind=ResourceKind.CRAFT))
    if existing is not None and existing.digest != expected:
        raise PreconditionFailedError(
            "index changed; fetch and review before retrying", parameter="/expected_index_digest"
        )


def publication_settled(
    existing: CraftIndex | None,
    revision: VerifiedRevision,
    by: str,
    source: CraftUri | None,
    *,
    expected: str | None,
) -> bool:
    """Report whether a publish, or an update when *expected* is given, would change nothing.

    Compare before preconditions, so a retried request succeeds with current state.
    """
    if expected is None:
        return first_publication_holds(existing, revision, by, source)
    return selection_holds(existing, revision)


def lifecycle_settled(
    uri: CraftUri, existing: CraftIndex | None, state: LifecycleChange | LifecycleClear, *, actor: str
) -> bool:
    """Report whether the requested deprecation or revocation already holds apart from its time."""
    return existing is not None and lifecycle_holds(
        existing, uri, {"by": actor, **state.document()} if isinstance(state, LifecycleChange) else None
    )


def revision_deletion_settled(uri: CraftUri, existing: CraftIndex | None) -> bool:
    """Report whether the pinned revision is already deleted."""
    return existing is not None and revision_deleted(existing, uri)


def check_lifecycle_uri(uri: CraftUri, *, revision: bool) -> None:
    """Require the operation's Craft-wide or revision-specific lifecycle address."""
    if (uri.digest is not None) != revision:
        raise InvalidParameterError(
            "revocation requires a pinned CraftUri" if revision else "deprecation requires an unpinned CraftUri"
        )


def check_deletion_uri(uri: CraftUri) -> None:
    """Require the Craft-wide address that deletion acts on."""
    if uri.digest is not None:
        raise InvalidParameterError("deletion requires an unpinned CraftUri")


def plan_deletion(index: CraftIndex, deletion: DeletionChange, stamp: str, *, actor: str) -> CraftTombstone:
    """Build the tombstone that replaces a reviewed index."""
    return delete_craft(index, Deletion(stamp, UserUri(actor), deletion.reason))


def plan_revision_deletion(  # noqa: PLR0913
    uri: CraftUri,
    index: CraftIndex,
    deletion: DeletionChange,
    stamp: str,
    *,
    actor: str,
    store_identity: StoreIdentity = exact_store,
) -> CraftIndex:
    """Mark a reviewed, non-default revision deleted in a new index."""
    if uri.digest is None:
        raise InvalidParameterError(
            "revision deletion requires a pinned CraftUri",
            reason=ErrorReason.CRAFT_URI_REVISION_REQUIRED,
            resource=Resource(kind=ResourceKind.REVISION),
        )
    record = index.revisions.get(uri.digest)
    if record is None:
        raise NotFoundError("revision is not published", resource=Resource(kind=ResourceKind.REVISION))
    if record.deleted is not None:
        raise DeletedError("revision was deleted", resource=Resource(kind=ResourceKind.REVISION))
    if uri.digest == index.default_revision_digest:
        raise InvalidParameterError(
            "the default revision cannot be deleted; select another default revision first",
            reason=ErrorReason.DEFAULT_REVISION_DELETION,
            resource=Resource(kind=ResourceKind.REVISION),
        )
    event = Deletion(stamp, UserUri(actor), deletion.reason)
    return delete_revision(index, uri, event, store_identity=store_identity)


def plan_lifecycle(  # noqa: PLR0913
    uri: CraftUri,
    index: CraftIndex | None,
    state: LifecycleChange | LifecycleClear,
    stamp: str,
    *,
    actor: str,
    store_identity: StoreIdentity = exact_store,
) -> tuple[CraftIndex, str]:
    """Build a lifecycle event after authorization and index precondition checks."""
    if index is None:
        raise NotFoundError("Craft is not published", resource=Resource(kind=ResourceKind.CRAFT))
    selected = uri.digest or index.default_revision_digest
    if selected not in index.revisions:
        raise NotFoundError("revision is not published", resource=Resource(kind=ResourceKind.REVISION))
    event_type = Revocation if uri.digest is not None else Deprecation
    event = (
        event_type(stamp, UserUri(actor), state.reason, state.replaced_by)
        if isinstance(state, LifecycleChange)
        else None
    )
    return set_lifecycle(index, uri, event, stamp, store_identity=store_identity), selected


_UNREACHABLE_SOURCE = (
    InvalidParameterError,
    NotFoundError,
    PermissionDeniedError,
    UnauthenticatedError,
    UnavailableError,
)


@dataclass(frozen=True)
class PreparedPublication:
    """Verified submission and the source evidence used to plan its publication."""

    revision: VerifiedRevision
    source: CraftUri | None


class PublicationChecks:
    """Verify publication inputs using an injected fetch operation for remote sources.

    The backend owns authorization and atomic writes. Recheck destination policy
    against the snapshot used for each attempted commit.
    """

    def __init__(self, fetch: Fetch, *, store_identity: StoreIdentity = exact_store) -> None:
        self.fetch, self.store_identity = fetch, store_identity

    def prepare(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> PreparedPublication:
        """Verify destination identity and any accessible pinned source's history."""
        if uri.digest is not None:
            raise InvalidParameterError("publication requires an unpinned CraftUri")
        with submission():
            revision = prepare_revision(files, uri.id)
        if source is not None:
            if source.id != uri.id or self.store_identity(source.store) == self.store_identity(uri.store):
                raise InvalidParameterError("source must pin the same ID in another store")
            self._check_source(source, revision)
        return PreparedPublication(revision, source)

    def plan(  # noqa: PLR0913
        self,
        uri: CraftUri,
        prepared: PreparedPublication,
        by: str,
        existing: CraftIndex | None,
        stamp: str,
        *,
        read_metadata: Callable[[CraftIndex], VerifiedCraftMetadata],
        read_revision: Callable[[CraftIndex, str], VerifiedRevision],
        retained: bool,
        audience: Audience | None,
    ) -> CraftIndex:
        """Validate destination state and retained bytes before planning publication."""
        revision = prepared.revision
        check_publication(revision, audience=audience)
        with stored_data():
            previous = read_metadata(existing) if existing is not None else None
        with submission():
            check_manifest_serialization(revision)
            check_craft_document_serialization(revision)
            index = select_revision(
                uri.store,
                existing,
                revision,
                RevisionPublication(stamp, UserUri(by), prepared.source, None),
                previous,
                store_identity=self.store_identity,
            )
        if retained or (existing is not None and revision.digest in existing.revisions):
            with stored_data():
                read_revision(index, revision.digest)
        return index

    def _check_source(self, source: CraftUri, revision: VerifiedRevision) -> None:
        if source.digest is None:
            raise InvalidParameterError("source must pin the same ID in another store")
        try:
            with stored_data():
                original = self.fetch(source)
        except UnsupportedSchemeError as exc:
            if exc.reason != ErrorReason.BACKEND_SCOPE_MISMATCH:
                raise
            return
        except _UNREACHABLE_SOURCE as exc:
            if exc.reason == ErrorReason.AUTHENTICATION_CHANGED:
                raise
            return
        with stored_data():
            index, verified = validate_fetch_result(source, original, store_identity=self.store_identity)
            reject_deleted_revision(index, verified.digest)
        if verified.digest != revision.digest:
            with submission():
                check_history(verified.metadata, revision.metadata, verified.digest)
