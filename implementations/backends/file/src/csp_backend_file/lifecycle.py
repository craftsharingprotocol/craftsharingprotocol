"""Atomic lifecycle changes using the shared portable index transition."""

from contextlib import ExitStack
from typing import cast

from csp_sdk.backend import (
    DeleteResult,
    DeletionChange,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    RevisionDeleteResult,
)
from csp_sdk.backend.model_errors import confirmed_rejection
from csp_sdk.model import CraftIndex, CraftTombstone
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.publication import index_timestamp
from csp_sdk.toolbox.publication import (
    check_deletion_uri,
    check_lifecycle_uri,
    check_precondition,
    lifecycle_settled,
    plan_deletion,
    plan_lifecycle,
    plan_revision_deletion,
    revision_deletion_settled,
)

from csp_backend_file.publication import StoreWriter
from csp_backend_file.reading import reader
from csp_backend_file.transaction import commit, remove, remove_revision


class FileLifecycle:
    """Change advisory and blocking state without rewriting retained revision bytes."""

    def __init__(self, writer: StoreWriter) -> None:
        self.writer = writer

    def deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Set or clear deprecation under the caller's reviewed index precondition."""
        check_lifecycle_uri(uri, revision=False)
        return self._change(uri, state, expected_index_digest)

    def revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Set or clear revocation on a pinned, published revision."""
        check_lifecycle_uri(uri, revision=True)
        return self._change(uri, state, expected_index_digest)

    def delete(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str) -> DeleteResult:
        """Replace the reviewed index with a tombstone and remove every revision file."""
        check_deletion_uri(uri)
        with ExitStack() as stack:
            with confirmed_rejection():
                files = stack.enter_context(self.writer.stores.open(uri.store, write=True))
                stored = reader(files, uri.store)
                stored.store_metadata()
                record = stored.record(uri.id)
                if isinstance(record, CraftTombstone):
                    remove(files, record, already_deleted=True)
                    return DeleteResult(uri, record)
                check_precondition(record, expected_index_digest)
                old = cast("CraftIndex", record)
                tombstone = plan_deletion(
                    old, deletion, index_timestamp(self.writer.clock(), old.updated_at), actor=self.writer.actor
                )
            remove(files, tombstone)
            return DeleteResult(uri, tombstone)

    def delete_revision(
        self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str
    ) -> RevisionDeleteResult:
        """Mark one non-default revision deleted in the reviewed index and remove its files."""
        with ExitStack() as stack:
            with confirmed_rejection():
                files = stack.enter_context(self.writer.stores.open(uri.store, write=True))
                stored = reader(files, uri.store)
                existing = self.writer.read(stored, uri)
                if existing is not None and revision_deletion_settled(uri, existing):
                    remove_revision(files, existing, uri.digest or "", already_deleted=True)
                    return RevisionDeleteResult(uri, existing)
                check_precondition(existing, expected_index_digest)
                old = cast("CraftIndex", existing)
                stamp = index_timestamp(self.writer.clock(), old.updated_at)
                index = plan_revision_deletion(uri, old, deletion, stamp, actor=self.writer.actor)
            remove_revision(files, index, uri.digest or "")
            return RevisionDeleteResult(uri, index)

    def _change(self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected: str) -> MutationResult:
        with ExitStack() as stack:
            with confirmed_rejection():
                files = stack.enter_context(self.writer.stores.open(uri.store, write=True))
                existing = self.writer.read(reader(files, uri.store), uri)
                if existing is not None and lifecycle_settled(uri, existing, state, actor=self.writer.actor):
                    return MutationResult(uri, uri.digest or existing.default_revision_digest, existing)
                check_precondition(existing, expected)
                old = cast("CraftIndex", existing)
                index, selected = plan_lifecycle(
                    uri, old, state, index_timestamp(self.writer.clock(), old.updated_at), actor=self.writer.actor
                )
            commit(files, index, None, create=False)
            return MutationResult(uri, selected, index)
