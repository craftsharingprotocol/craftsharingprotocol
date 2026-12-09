"""Conditional filesystem publication using shared portable transitions."""

from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime

from csp_sdk.backend import MutationResult
from csp_sdk.backend.model_errors import confirmed_rejection
from csp_sdk.model import CraftIndex
from csp_sdk.model.identity import CraftUri, UserUri
from csp_sdk.model.publication import index_timestamp
from csp_sdk.model.revision import RevisionFiles, check_publication
from csp_sdk.toolbox.file_store import FileStoreReader, revision_root
from csp_sdk.toolbox.publication import PublicationChecks, check_precondition, publication_settled

from csp_backend_file.audience import observe_audience
from csp_backend_file.filesystem import FileStores
from csp_backend_file.reading import reader, revision_browser_url
from csp_backend_file.transaction import commit


class StoreWriter:
    """Serialize mutations and enforce reviewed state under a store-wide lock."""

    def __init__(self, stores: FileStores, actor: UserUri, clock: Callable[[], datetime]) -> None:
        self.stores, self.actor, self.clock = stores, actor, clock

    def read(self, source: FileStoreReader, uri: CraftUri) -> CraftIndex | None:
        """Validate the destination Craft, failing with Deleted for a deleted Craft."""
        source.store_metadata()
        return source.index(uri.id)


class FilePublication:
    """Commit verified immutable revisions and authoritative indices atomically."""

    def __init__(self, writer: StoreWriter, checks: PublicationChecks) -> None:
        self.writer = writer
        self.checks = checks

    def publish(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        """Create a previously unpublished Craft."""
        return self._change(uri, files, None, source)

    def update(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected_index_digest: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        """Select a revision only while the reviewed authoritative index is current."""
        return self._change(uri, files, expected_index_digest, source)

    def _change(
        self,
        uri: CraftUri,
        bundle: RevisionFiles,
        expected: str | None,
        source: CraftUri | None,
    ) -> MutationResult:
        with confirmed_rejection():
            prepared = self.checks.prepare(uri, bundle, source)
        by = self.writer.actor
        verified = prepared.revision
        browser_url = revision_browser_url(self.writer.stores, uri, verified.digest)
        with ExitStack() as stack:
            with confirmed_rejection():
                files = stack.enter_context(self.writer.stores.open(uri.store, write=True))
                stored = reader(files, uri.store)
                old = self.writer.read(stored, uri)
                if old is not None and publication_settled(old, verified, by, source, expected=expected):
                    check_publication(verified, audience=observe_audience(self.writer.stores, uri.store, files))
                    stored.revision(old, verified.digest)
                    return MutationResult(uri, verified.digest, old, browser_url)
                check_precondition(old, expected)
                prefix = revision_root(uri.id, verified.digest)
                retained = any(path.startswith(prefix) for path in stored.entries_for(prefix))
                index = self.checks.plan(
                    uri,
                    prepared,
                    by,
                    old,
                    index_timestamp(self.writer.clock(), old.updated_at if old else None),
                    read_metadata=stored.metadata,
                    read_revision=stored.revision,
                    retained=retained,
                    audience=observe_audience(self.writer.stores, uri.store, files),
                )
            commit(files, index, None if retained else bundle, create=old is None)
            return MutationResult(uri, verified.digest, index, browser_url)
