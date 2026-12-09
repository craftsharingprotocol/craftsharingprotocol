"""Conditional publication plans over GitHub repository snapshots."""

import random
from collections.abc import Callable
from datetime import datetime
from typing import cast

from csp_sdk.backend import DeleteResult, DeletionChange, MutationResult
from csp_sdk.backend.model_errors import confirmed_rejection, stored_data
from csp_sdk.errors import PermissionDeniedError, UnavailableError
from csp_sdk.model import CraftIndex, CraftTombstone
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME, catalog_document, stored_summary
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.publication import index_timestamp
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, catalog_index_fields
from csp_sdk.model.store import CRAFTS_DIR, REVISIONS_DIR, ROOT
from csp_sdk.toolbox.file_store import revision_root
from csp_sdk.toolbox.publication import check_precondition, plan_deletion

from csp_backend_github.api import RefUpdateRejectedError
from csp_backend_github.repository import Snapshot
from csp_backend_github.store_reader import StoreReader

ChangeResult = tuple[CraftIndex, str, dict[str, File | None], dict | None]
ChangePlan = Callable[[Snapshot, CraftIndex | None, str], ChangeResult]
# Authorize the request against a snapshot and report whether its intended result already holds.
Settled = Callable[[Snapshot, CraftIndex], bool]


class StoreWriter:
    """Apply conditional plans, retrying only confirmed branch conflicts."""

    def __init__(
        self, reader: StoreReader, clock: Callable[[], datetime], sleep: Callable[[float], None], attempts: int = 4
    ) -> None:
        self.reader, self.clock, self.sleep, self.attempts = reader, clock, sleep, attempts

    def change(  # noqa: PLR0913
        self,
        uri: CraftUri,
        expected: str | None,
        plan: ChangePlan,
        *,
        publication: bool = False,
        purge_path: str | None = None,
        settled: Settled | None = None,
    ) -> MutationResult:
        """Pin the authenticated caller throughout validation, retries and acknowledgement.

        When *settled* reports that the intended result already holds, return the current
        index unchanged before checking the precondition.
        """
        with self.reader.repository.api.write_scope():
            return self._change(uri, expected, plan, publication=publication, purge_path=purge_path, settled=settled)

    def _change(  # noqa: PLR0913
        self,
        uri: CraftUri,
        expected: str | None,
        plan: ChangePlan,
        *,
        publication: bool,
        purge_path: str | None,
        settled: Settled | None,
    ) -> MutationResult:
        """Revalidate a mutation plan against each candidate branch head."""
        blobs: dict[bytes, str] = {}
        for attempt in range(self.attempts):
            with confirmed_rejection():
                with stored_data():
                    snapshot = self.reader.snapshot(uri.store, identity=uri.id)
                    if not snapshot.writable:
                        raise PermissionDeniedError("write access is required")
                    existing = self.reader.index(snapshot, uri.id)
                    already_settled = existing is not None and settled is not None and settled(snapshot, existing)
                if already_settled and existing is not None:
                    selected = uri.digest or existing.default_revision_digest
                    if purge_path is None:
                        browser_url = self.reader.revision_url(snapshot.head, uri, selected) if publication else None
                        return MutationResult(uri, selected, existing, browser_url)
                    index, files = existing, {}
                else:
                    with stored_data():
                        check_precondition(existing, expected)
                        if publication and existing is not None:
                            snapshot = self.reader.repository.publication_snapshot(snapshot, identity=uri.id)
                            prefix = revision_root(uri.id, existing.default_revision_digest)
                            self.reader.repository.prefetch(
                                snapshot, [prefix + CRAFT_MANIFEST_FILENAME, prefix + CRAFT_DOCUMENT_FILENAME]
                            )
                    snapshot, catalog = self.reader.publication_catalog(snapshot)
                    stamp = index_timestamp(self.clock(), existing.updated_at if existing else None)
                    index, selected, files, summary = plan(snapshot, existing, stamp)
                    index_path = f"{ROOT}{CRAFTS_DIR}/{uri.id}/{CRAFT_INDEX_FILENAME}"
                    files[index_path] = File(index_path, index.raw)
                    summaries = {entry.uri.id: stored_summary(entry) for entry in catalog}
                    if summary is None:
                        summary = summaries[index.id]
                        summary.pop("deprecated", None)
                        summary.update(catalog_index_fields(index))
                    summaries[index.id] = summary
                    catalog_path = ROOT + CRAFT_CATALOG_FILENAME
                    files[catalog_path] = File(catalog_path, catalog_document(snapshot.store, summaries))
            try:
                if purge_path is not None:
                    self.reader.repository.commit_deletion(snapshot, files, purge_path)
                    return MutationResult(uri, selected, index)
                head = self.reader.repository.commit(snapshot, files, blobs=blobs)
                browser_url = self.reader.revision_url(head, uri, selected) if publication else None
                return MutationResult(uri, selected, index, browser_url)
            except RefUpdateRejectedError:
                self.backoff(attempt)
        raise UnavailableError("concurrent writers prevented publication")

    def delete(self, uri: CraftUri, deletion: DeletionChange, expected: str) -> DeleteResult:
        """Publish a tombstone together with the rewrite of every revision's history."""
        revisions = f"{ROOT}{CRAFTS_DIR}/{uri.id}/{REVISIONS_DIR}/"
        with self.reader.repository.api.write_scope():
            for attempt in range(self.attempts):
                with confirmed_rejection():
                    with stored_data():
                        snapshot = self.reader.snapshot(uri.store, identity=uri.id)
                        if not snapshot.writable:
                            raise PermissionDeniedError("write access is required")
                        existing = self.reader.record(snapshot, uri.id)
                    files: dict[str, File | None] = {}
                    if isinstance(existing, CraftTombstone):
                        tombstone = existing
                    else:
                        check_precondition(existing, expected)
                        existing = cast("CraftIndex", existing)
                        snapshot, catalog = self.reader.publication_catalog(snapshot)
                        stamp = index_timestamp(self.clock(), existing.updated_at)
                        tombstone = plan_deletion(existing, deletion, stamp, actor=snapshot.actor)
                        index_path = f"{ROOT}{CRAFTS_DIR}/{uri.id}/{CRAFT_INDEX_FILENAME}"
                        files[index_path] = File(index_path, tombstone.raw)
                        summaries = {entry.uri.id: stored_summary(entry) for entry in catalog if entry.uri.id != uri.id}
                        catalog_path = ROOT + CRAFT_CATALOG_FILENAME
                        files[catalog_path] = File(catalog_path, catalog_document(snapshot.store, summaries))
                try:
                    self.reader.repository.commit_deletion(snapshot, files, revisions)
                    return DeleteResult(uri, tombstone)
                except RefUpdateRejectedError:
                    self.backoff(attempt)
        raise UnavailableError("concurrent writers prevented deletion")

    def backoff(self, attempt: int) -> None:
        """Wait with jitter before retrying a confirmed branch conflict, except after the last attempt."""
        if attempt + 1 < self.attempts:
            self.sleep(random.uniform(0.01, 0.05) * (2**attempt))  # noqa: S311
