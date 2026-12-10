"""Workspace publication operations through registered SDK backends."""

from __future__ import annotations

import warnings
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from csp_sdk.backend import (
    DeleteResult,
    DeletionChange,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    ResolveResult,
    RevisionDeleteResult,
    submission,
)
from csp_sdk.client import Client
from csp_sdk.errors import (
    DeletedError,
    InvalidParameterError,
    MissingRequiredMethodError,
    NotFoundError,
    OperationError,
)
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri
from csp_sdk.model.index import CraftIndex
from csp_sdk.model.revision import VerifiedRevision
from csp_sdk.toolbox.publication import check_deletion_uri, check_lifecycle_uri

from csp.formats.sharing import SharingConditions
from csp.ops.results import RETRY_NOTE, mutation_attempt
from csp.workflow.audit import require_audit_for_destination
from csp.workflow.unknown_fields import unknown_fields_warning
from csp.workspace import Workspace
from csp.workspace.backend_connection import connect_store, store_actor
from csp.workspace.providers.craft_submission_fs import read_revision
from csp.workspace.store_registry import resolve_store_uri


def resolve_destination(ws: Workspace, value: str | None) -> StoreUri:
    entries = ws.vault.stores_fs_provider().registrations()
    if value is None:
        defaults = [entry for entry in entries if entry.destination and entry.default_destination]
        if len(defaults) != 1:
            raise ValueError("select --store URI or configure one default publishing destination")
        return defaults[0].uri
    uri = resolve_store_uri(value, entries)
    if any(entry.uri == uri and not entry.destination for entry in entries):
        raise ValueError(f"store {value!r} is not a publishing destination")
    return uri


def _check_local_review(ws: Workspace, store: StoreUri, revision: VerifiedRevision, path: Path) -> None:
    """Apply workspace policy before contacting a publishing backend."""
    if ws.is_draft_store(store):
        return
    from csp.workflow.audit import require_cleared_audit
    from csp.workflow.declines import require_publishable

    require_publishable(ws, revision.metadata.id, revision.digest)
    require_cleared_audit(ws, revision, path)


def require_releasable(
    ws: Workspace, store: StoreUri, revision: VerifiedRevision, path: Path
) -> SharingConditions | None:
    """Check that a prepared copy applies to the selected canonical destination."""
    preparation = ws.craft_scratch_fs_provider().preparation_for(path)
    if preparation is None:
        return None
    if str(store) not in preparation.destinations:
        raise ValueError("this working copy was prepared for other destinations; clean the craft for this store")
    if ws.is_draft_store(store):
        return None
    if preparation.revision != revision.digest:
        raise ValueError("prepared content changed; clean the craft again, audit it and review before publishing")
    if preparation.questions:
        raise ValueError("sharing questions remain unresolved; clean again with --context answering them, then review")
    outcome = preparation.outcomes.get(str(store))
    if outcome == "published":
        raise ValueError("this prepared revision is already published to this destination")
    return preparation.destinations[str(store)]


def require_active_draft(uri: CraftUri, index: CraftIndex) -> None:
    """Refuse a draft deprecated without a replacement: it was discarded and must be restored first."""
    deprecation = index.deprecated
    if deprecation is None or deprecation.replaced_by:
        return
    raise ValueError(
        f"draft {uri} was discarded: {deprecation.reason}. Restore it with "
        f"`csp craft undeprecate '{uri}' --expected-index-digest {index.digest} --reason '<reason>'` before sharing it"
    )


def revoked_default_error(uri: CraftUri, index: CraftIndex) -> ValueError:
    """Explain a revoked default and list up to five newest revisions that are not revoked or deleted."""
    message = f"The default revision of {uri} is revoked"
    if index.deprecated is not None:
        return ValueError(f"{message}, and the craft is deprecated, so no other revision is offered")
    usable = []
    for digest, record in index.revisions.items():
        if record.revoked is None and record.deleted is None:
            usable.append((record.published_at, digest))
    usable.sort(reverse=True)
    if not usable:
        return ValueError(f"{message}, and every other revision is revoked or deleted")
    lines = [f"{message}. Copy one of its newest usable revisions instead:"]
    for number, (published_at, digest) in enumerate(usable[:5], 1):
        lines.append(f"  {number}. {CraftUri(uri.store, index.id, digest)}  (published {published_at})")
    return ValueError("\n".join(lines))


def _require_draft_not_discarded(
    ws: Workspace, destination: StoreUri, craft_id: str, upstream: CraftUri | None
) -> None:
    """Refuse sharing a draft's copy while the draft is discarded. Copies from other stores are exempt."""
    if ws.is_draft_store(destination) or (upstream is not None and not ws.is_draft_store(upstream.store)):
        return
    draft = CraftUri(ws.draft_store_fs_provider().uri(), craft_id)
    with connect_store(ws, draft.store) as client:
        try:
            fetched = client.fetch_content(draft)
        except (NotFoundError, DeletedError):
            return
    require_active_draft(draft, fetched.latest_index)


class _SharingConditionsChangedError(ValueError):
    pass


def _check_conditions(current: ResolveResult | None, expected: SharingConditions | None) -> None:
    if expected is None:
        return
    if current is None:
        raise MissingRequiredMethodError("server does not advertise stores/resolve; cannot recheck sharing conditions")
    if (
        SharingConditions(store_metadata_digest=current.store_metadata_digest, store_audience=current.store_audience)
        != expected
    ):
        raise _SharingConditionsChangedError(
            "sharing conditions changed; clean the craft again, audit it and review before publishing"
        )


def staged_source(ws: Workspace, path: Path, source: str | None) -> CraftUri | None:
    """Return the publication's source: the one a working copy was copied from, or *source*."""
    preparation = ws.craft_scratch_fs_provider().preparation_for(path)
    staged = CraftUri.parse(preparation.source_uri) if preparation and preparation.source_uri else None
    given = CraftUri.parse(source) if source is not None else None
    if staged is not None and given is not None and given != staged:
        if (given.id, given.digest) != (staged.id, staged.digest) or not _same_source_store(
            ws, staged.store, given.store
        ):
            raise ValueError(f"this working copy was copied from {staged}; omit --source or pass that CraftUri")
    return staged or given


def _same_source_store(ws: Workspace, staged: StoreUri, given: StoreUri) -> bool:
    if staged == given:
        return True
    with connect_store(ws, staged) as client:
        resolver = client.store_resolver
        return resolver is not None and resolver.canonical_store(staged) == resolver.canonical_store(given)


def _confirm_publication(
    client: Client, uri: CraftUri, revision: VerifiedRevision, by: UserUri | None, source: CraftUri | None
) -> MutationResult:
    pinned = CraftUri(uri.store, uri.id, revision.digest)
    try:
        fetched = client.fetch(pinned)
    except (NotFoundError, DeletedError):
        fetched = None
    if fetched is not None:
        record = fetched.index.revisions[revision.digest]
        if record.source == source and record.by == store_actor(client, uri.store, configured=by):
            return MutationResult(
                replace(fetched.uri, digest=None), revision.digest, fetched.index, fetched.browser_url
            )
    raise ValueError(
        f"sharing conditions changed and the pending publication of {pinned} could not be confirmed; "
        "review the destination results before cleaning with --replace-pending"
    )


def publish_revision(
    client: Client,
    uri: CraftUri,
    revision: VerifiedRevision,
    by: UserUri | None,
    upstream: CraftUri | None,
    *,
    current: ResolveResult | None = None,
    expected_conditions: SharingConditions | None = None,
    before_write: Callable[[], None] | None = None,
    retry_guidance: str = RETRY_NOTE,
    retry_pending: bool = False,
) -> MutationResult:
    try:
        _check_conditions(current, expected_conditions)
    except _SharingConditionsChangedError:
        if retry_pending:
            return _confirm_publication(client, uri, revision, by, upstream)
        raise
    if client.publisher is None:
        raise MissingRequiredMethodError("server does not advertise crafts/publish")
    if before_write is not None:
        before_write()
    with mutation_attempt(f"{uri} (digest {revision.digest})", guidance=retry_guidance):
        return client.publisher.publish(uri, revision.files, upstream)


def _require_approved_revision(revision: VerifiedRevision, approved_revision: str) -> None:
    if revision.digest != approved_revision:
        raise ValueError("the working copy differs from the approved revision; review and approve it again")


def publish(
    ws: Workspace,
    path: Path,
    *,
    approved_revision: str,
    store: str | None = None,
    source: str | None = None,
    warn: Callable[[str], None] = warnings.warn,
) -> MutationResult:
    """Publish exact audited files. A prepared destination records an attempt until it succeeds."""
    staging = ws.craft_scratch_fs_provider()
    with staging.lock(path):
        with submission():
            revision = read_revision(path)
        _require_approved_revision(revision, approved_revision)
        destination = resolve_destination(ws, store)
        _check_local_review(ws, destination, revision, path)
        preparation = staging.preparation_for(path)
        upstream = staged_source(ws, path, source)
        _require_draft_not_discarded(ws, destination, revision.metadata.id, upstream)

        def before_write() -> None:
            staging.outcome(path, destination, "unknown")

        by = ws.identity.write_account(destination)
        with connect_store(ws, destination, user_uri=by) as client:
            current = client.store_resolver.resolve(destination) if client.store_resolver is not None else None
            if current is not None and current.store_uri != destination:
                destination = resolve_destination(ws, str(current.store_uri))
            conditions = require_releasable(ws, destination, revision, path)
            require_audit_for_destination(ws, revision, destination, conditions)
            previous = preparation.outcomes.get(str(destination)) if preparation is not None else None
            try:
                result = publish_revision(
                    client,
                    CraftUri(destination, revision.metadata.id),
                    revision,
                    by,
                    upstream,
                    current=current,
                    expected_conditions=conditions,
                    before_write=before_write if preparation is not None else None,
                    retry_pending=previous == "unknown",
                )
            except OperationError as exc:
                if preparation is not None and not exc.retryable:
                    staging.outcome(path, destination, previous)
                raise
        if preparation is not None:
            try:
                preparation = staging.outcome(path, destination, "published")
                copy = staging.copy_at(path)
                if copy is not None and all(
                    preparation.outcomes.get(uri) == "published" for uri in preparation.destinations
                ):
                    staging.clear(copy)
            except OSError as exc:
                warn(
                    f"published, but progress or cleanup at {path} could not be saved: {exc}; publishing again is safe"
                )
        _warn_unknown_fields(revision, destination, warn)
        return result


def update(
    ws: Workspace,
    craft_uri: str,
    path: Path,
    *,
    approved_revision: str,
    expected_index_digest: str,
    source: str | None = None,
    warn: Callable[[str], None] = warnings.warn,
) -> MutationResult:
    """Replace a publication only while its reviewed index remains current."""
    uri = CraftUri.parse(craft_uri)
    if uri.digest is not None:
        raise ValueError("update requires an unpinned CraftUri")
    with submission():
        revision = read_revision(path)
    _require_approved_revision(revision, approved_revision)
    if revision.metadata.id != uri.id:
        raise ValueError("CRAFT.md identity differs from the requested publication")
    _check_local_review(ws, uri.store, revision, path)
    upstream = staged_source(ws, path, source)
    _require_draft_not_discarded(ws, uri.store, revision.metadata.id, upstream)
    by = ws.identity.write_account(uri.store)
    with connect_store(ws, uri.store, user_uri=by) as client:
        if client.updater is None:
            raise MissingRequiredMethodError("server does not advertise crafts/update")
        current = client.store_resolver.resolve(uri.store) if client.store_resolver is not None else None
        if current is not None:
            uri = replace(uri, store=current.store_uri)
        conditions = require_releasable(ws, uri.store, revision, path)
        require_audit_for_destination(ws, revision, uri.store, conditions)
        _check_conditions(current, conditions)
        with mutation_attempt(f"{uri} (digest {revision.digest})"):
            result = client.updater.update(uri, revision.files, expected_index_digest, upstream)
    _warn_unknown_fields(revision, uri.store, warn)
    _retire_working_copy(ws, revision, warn)
    return result


def _retire_working_copy(ws: Workspace, revision: VerifiedRevision, warn: Callable[[str], None]) -> None:
    """Remove the working copy that this update's revision was derived from, since it is now outdated."""
    parent = revision.metadata.document()["provenance"][-1].get("parent")
    if parent is None:
        return
    try:
        retired = ws.craft_scratch_fs_provider().retire(revision.metadata.id, parent)
    except (OSError, ValueError) as exc:
        warn(f"published, but the outdated working copy of {revision.metadata.id} could not be removed: {exc}")
        return
    if retired is not None:
        warn(f"removed the outdated working copy at {retired}; stage the new revision to edit again")


def _warn_unknown_fields(revision: VerifiedRevision, store: StoreUri, warn: Callable[[str], None]) -> None:
    for message in unknown_fields_warning(
        revision.metadata, f"published unchanged to {store}; their audience cannot be checked"
    ):
        warn(message)


def _lifecycle_change(reason: str, replaced_by: list[str] | None, clear: bool) -> LifecycleChange | LifecycleClear:
    if clear and replaced_by is not None:
        raise ValueError("--clear cannot combine with --replaced-by")
    if clear:
        return LifecycleClear(reason)
    replacements = tuple(CraftUri.parse(value) for value in replaced_by or ())
    return LifecycleChange(reason, replacements)


def deprecate(
    ws: Workspace,
    craft_uri: str,
    *,
    expected_index_digest: str,
    reason: str,
    replaced_by: list[str] | None = None,
    clear: bool = False,
) -> MutationResult:
    """Set or clear craft deprecation using the reviewed publication index."""
    uri = CraftUri.parse(craft_uri)
    check_lifecycle_uri(uri, revision=False)
    change = _lifecycle_change(reason, replaced_by, clear)
    with connect_store(ws, uri.store, user_uri=ws.identity.write_account(uri.store)) as client:
        if client.deprecator is None:
            raise MissingRequiredMethodError("server does not advertise crafts/deprecate")
        with mutation_attempt(str(uri)):
            return client.deprecator.deprecate(uri, change, expected_index_digest)


def revoke(
    ws: Workspace,
    craft_uri: str,
    *,
    expected_index_digest: str,
    reason: str,
    replaced_by: list[str] | None = None,
    clear: bool = False,
) -> MutationResult:
    """Set or clear revocation for one pinned revision using its reviewed index."""
    uri = CraftUri.parse(craft_uri)
    check_lifecycle_uri(uri, revision=True)
    change = _lifecycle_change(reason, replaced_by, clear)
    with connect_store(ws, uri.store, user_uri=ws.identity.write_account(uri.store)) as client:
        if client.revoker is None:
            raise MissingRequiredMethodError("server does not advertise crafts/revisions/revoke")
        with mutation_attempt(str(uri)):
            return client.revoker.revoke(uri, change, expected_index_digest)


def delete(ws: Workspace, craft_uri: str, *, expected_index_digest: str, reason: str | None = None) -> DeleteResult:
    """Delete a craft and every revision using the reviewed index, then discard local copies."""
    uri = CraftUri.parse(craft_uri)
    check_deletion_uri(uri)
    change = DeletionChange(reason)
    with connect_store(ws, uri.store, user_uri=ws.identity.write_account(uri.store)) as client:
        if client.deleter is None:
            raise MissingRequiredMethodError("server does not advertise crafts/delete")
        with mutation_attempt(str(uri)):
            result = client.deleter.delete(uri, change, expected_index_digest)
    ws.fetched_fs_provider().discard(uri.id)
    return result


def delete_revision(
    ws: Workspace, craft_uri: str, *, expected_index_digest: str, reason: str | None = None
) -> RevisionDeleteResult:
    """Delete one non-default revision using the reviewed index, then discard its local copy."""
    uri = CraftUri.parse(craft_uri)
    if uri.digest is None:
        raise InvalidParameterError("revision deletion requires a pinned CraftUri")
    change = DeletionChange(reason)
    with connect_store(ws, uri.store, user_uri=ws.identity.write_account(uri.store)) as client:
        if client.revision_deleter is None:
            raise MissingRequiredMethodError("server does not advertise crafts/revisions/delete")
        with mutation_attempt(str(uri)):
            result = client.revision_deleter.delete_revision(uri, change, expected_index_digest)
    ws.fetched_fs_provider().discard(uri.id, uri.digest)
    return result
