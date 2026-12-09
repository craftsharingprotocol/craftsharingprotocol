"""Idempotent Craft mutation checks for a caller-provided disposable store."""

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import TypeVar

from csp_sdk.backend import (
    BackendOperations,
    DeletionChange,
    Deprecate,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    Revoke,
)
from csp_sdk.client.client import Client
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.testing.reads import check_error, require

_STALE = "sha256:" + "0" * 64
T = TypeVar("T")


def _required(operation: T | None, name: str) -> T:
    if operation is None:
        raise ValueError(f"check_craft_replays requires {name}")
    return operation


def _acknowledgement_uris(target: BackendOperations | Client, uri: CraftUri) -> set[CraftUri]:
    if isinstance(target, Client):
        resolver = target.store_resolver
        return {uri} if resolver is None else {replace(uri, store=resolver.resolve(uri.store).store_uri)}
    if target.resolve is None:
        return {uri}
    canonical = target.resolve(uri.store).store_uri
    if canonical != uri.store:
        require(target.resolve(canonical).store_uri == canonical, "store identity changed on confirmation")
    return {uri, replace(uri, store=canonical)}


def check_craft_replays(  # noqa: PLR0913, PLR0915, PLR0917
    target: BackendOperations | Client,
    uri: CraftUri,
    first: RevisionFiles,
    replacement: RevisionFiles,
    by: str,
    snapshot: Callable[[], object],
) -> None:
    """Replay each Craft mutation without changing committed state or issuing another write.

    Supply an absent unpinned Craft, its first revision, and a different revision extending it.
    The snapshot must capture comparable backend state and any available write-attempt evidence.
    """
    if isinstance(target, Client):
        publish = _required(target.publisher, "publish").publish
        update = _required(target.updater, "update").update
        deprecate = _required(target.deprecator, "deprecate").deprecate
        revoke = _required(target.revoker, "revoke").revoke
        delete_revision = _required(target.revision_deleter, "delete_revision").delete_revision
        delete = _required(target.deleter, "delete").delete
    else:
        publish = _required(target.publish, "publish")
        update = _required(target.update, "update")
        deprecate = _required(target.deprecate, "deprecate")
        revoke = _required(target.revoke, "revoke")
        delete_revision = _required(target.delete_revision, "delete_revision")
        delete = _required(target.delete, "delete")

    def replay(
        send: Callable[[], object], committed: object, operation: str, *, publication_after_lifecycle: bool = False
    ) -> None:
        before = snapshot()
        result = send()
        if publication_after_lifecycle and isinstance(result, MutationResult):
            result = replace(result, browser_url=None)
        require(result == committed, f"{operation} replay returned a different acknowledgement")
        require(snapshot() == before, f"{operation} replay changed storage or attempted a write")

    def reject(send: Callable[[], object], code: str, operation: str) -> None:
        before = snapshot()
        error = check_error(send, code)
        require(not error.retryable, f"{operation} conflict was retryable")
        if code == "AlreadyExists":
            require(error.reason is None, f"{operation} returned an unexpected reason for an existing ID")
        require(snapshot() == before, f"rejected {operation} changed storage or attempted a write")

    def lifecycle(
        change: Deprecate | Revoke,
        address: CraftUri,
        expected: str,
        wanted: LifecycleChange | LifecycleClear,
        other: LifecycleChange,
    ) -> MutationResult:
        applied = change(address, wanted, expected)
        operation = "deprecate" if address.digest is None else "revoke"
        for digest in (expected, applied.index.digest, _STALE):
            replay(partial(change, address, wanted, digest), applied, operation)
        reject(partial(change, address, other, expected), "PreconditionFailed", operation)
        return applied

    published = publish(uri, first)
    require(published.index.revisions[published.revision].by == by, "publication has the wrong actor")
    allowed_uris = _acknowledgement_uris(target, uri)
    require(published.uri in allowed_uris, "unexpected publication acknowledgement identity")
    replay(partial(publish, uri, first), published, "publish")
    reject(partial(publish, uri, replacement), "AlreadyExists", "publish")

    state = LifecycleChange("Review required")
    clear = LifecycleClear("Review complete")
    different = LifecycleChange("Another reason")
    deprecated = lifecycle(deprecate, uri, published.index.digest, state, different)
    replay(partial(publish, uri, first), deprecated, "publish after deprecation", publication_after_lifecycle=True)
    replay(
        partial(update, uri, first, published.index.digest),
        deprecated,
        "update after deprecation",
        publication_after_lifecycle=True,
    )
    restored = lifecycle(deprecate, uri, deprecated.index.digest, clear, state)

    reject(partial(update, uri, replacement, published.index.digest), "PreconditionFailed", "update")
    updated = update(uri, replacement, restored.index.digest)
    for digest in (restored.index.digest, updated.index.digest, _STALE):
        replay(partial(update, uri, replacement, digest), updated, "update")
    reject(partial(update, uri, first, restored.index.digest), "PreconditionFailed", "update")
    reject(partial(publish, uri, first), "AlreadyExists", "publish after update")

    pinned = CraftUri(uri.store, uri.id, published.revision)
    revoked = lifecycle(revoke, pinned, updated.index.digest, state, different)
    cleared = lifecycle(revoke, pinned, revoked.index.digest, clear, state)

    deletion = DeletionChange("Remove the old revision")
    removed = delete_revision(pinned, deletion, cleared.index.digest)
    require(
        removed.uri in {replace(allowed, digest=pinned.digest) for allowed in allowed_uris},
        "unexpected revision deletion acknowledgement",
    )
    replay(partial(delete_revision, pinned, deletion, cleared.index.digest), removed, "delete revision")
    replay(partial(delete_revision, pinned, deletion, removed.index.digest), removed, "delete revision")
    replay(partial(delete_revision, pinned, DeletionChange(), _STALE), removed, "delete revision")
    default = CraftUri(uri.store, uri.id, updated.revision)
    reject(partial(delete_revision, default, deletion, cleared.index.digest), "PreconditionFailed", "delete revision")

    deletion = DeletionChange("Remove the Craft")
    deleted = delete(uri, deletion, removed.index.digest)
    require(
        deleted.uri in allowed_uris,
        "unexpected Craft deletion acknowledgement",
    )
    replay(partial(delete, uri, deletion, removed.index.digest), deleted, "delete Craft")
    replay(partial(delete, uri, DeletionChange(), _STALE), deleted, "delete Craft")
