"""Craft retrieval, publication and lifecycle operations over immutable repository snapshots."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from urllib.parse import parse_qsl, quote, urlsplit

from csp_sdk.backend import (
    DeleteResult,
    DeletionChange,
    FetchResult,
    FileLink,
    FileLinkPolicy,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    RevisionDeleteResult,
)
from csp_sdk.backend.model_errors import confirmed_rejection, submission
from csp_sdk.errors import (
    ErrorReason,
    NotFoundError,
    Resource,
    ResourceKind,
    UnavailableError,
)
from csp_sdk.model import CraftIndex
from csp_sdk.model.audience import Audience
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.publication import select_fetch_revision
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    catalog_summary,
    check_publication,
    inspect_manifest,
)
from csp_sdk.toolbox.file_store import check_file_request, revision_root
from csp_sdk.toolbox.publication import (
    PublicationChecks,
    check_deletion_uri,
    check_lifecycle_uri,
    lifecycle_settled,
    plan_lifecycle,
    plan_revision_deletion,
    publication_settled,
    revision_deletion_settled,
)

from csp_backend_github.addressing import store_identity
from csp_backend_github.audience import observe_audience
from csp_backend_github.repository import Snapshot
from csp_backend_github.store_reader import StoreReader
from csp_backend_github.transactions import ChangePlan, ChangeResult, Settled, StoreWriter

_StoreRead = tuple[Snapshot, dict[str, CraftIndex | Exception | None]]


class GitHubRetrieval:
    """Read verified revision files or catalog metadata from one snapshot."""

    def __init__(self, reader: StoreReader) -> None:
        self.reader = reader
        self._fetches: ContextVar[dict[CraftUri, FetchResult] | None] = ContextVar("github_fetches", default=None)
        self._reads: ContextVar[dict[StoreUri, _StoreRead | Exception] | None] = ContextVar(
            "github_fetch_reads", default=None
        )

    @contextmanager
    def fetch_scope(self) -> Iterator[None]:
        """Share store validation within one read operation, isolated from other callers."""
        if self._reads.get() is not None:
            yield
            return
        token = self._reads.set({})
        fetches_token = self._fetches.set({})
        try:
            with self.reader.repository.api.read_scope(), self.reader.repository.file_scope():
                yield
        finally:
            self._fetches.reset(fetches_token)
            self._reads.reset(token)

    def _store(self, store: StoreUri) -> _StoreRead:
        store = self.reader.repository.canonical(store)
        reads = self._reads.get()
        if reads is not None and store in reads:
            cached = reads[store]
            if isinstance(cached, Exception):
                raise cached
            return cached
        try:
            snapshot = self.reader.snapshot(store)
            result: _StoreRead = snapshot, {}
        except Exception as exc:
            if reads is not None:
                reads[store] = exc
            raise
        if reads is not None:
            reads[store] = result
        return result

    def _index(self, uri: CraftUri) -> tuple[Snapshot, CraftIndex]:
        snapshot, indices = self._store(uri.store)
        if uri.id not in indices:
            try:
                indices[uri.id] = self.reader.index(snapshot, uri.id)
            except Exception as exc:
                indices[uri.id] = exc
                raise
        index = indices[uri.id]
        if isinstance(index, Exception):
            raise index
        if index is None:
            raise NotFoundError("Craft is not published", resource=Resource(kind=ResourceKind.CRAFT))
        return snapshot, index

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Retrieve the manifest, entrypoint and current authoritative index."""
        fetches = self._fetches.get()
        if fetches is not None and uri in fetches:
            return fetches[uri]
        direct = self.reader.fetch(uri)
        if direct is not None:
            if fetches is not None:
                fetches[uri] = direct
            return direct
        snapshot, index = self._index(uri)
        selected = select_fetch_revision(index, uri)
        return FetchResult(
            uri,
            index,
            self.reader.entrypoint(snapshot, index, selected).files,
            self.reader.revision_url(snapshot.head, uri, selected),
        )

    def fetch_revision(self, uri: CraftUri) -> FetchResult:
        """Retrieve the complete revision for source verification during publication."""
        snapshot, index = self._index(uri)
        selected = uri.digest or index.default_revision_digest
        return FetchResult(
            uri,
            index,
            self.reader.revision(snapshot, index, selected).files,
            self.reader.revision_url(snapshot.head, uri, selected),
        )

    def fetch_file(self, uri: CraftUri, path: str) -> File:
        """Return one verified file from a published, pinned revision."""
        selected = check_file_request(uri, path)
        if path in {CRAFT_MANIFEST_FILENAME, CRAFT_DOCUMENT_FILENAME}:
            return self.fetch(uri).files.get(path)
        snapshot, index = self._index(uri)
        return self.reader.revision_file(snapshot, index, selected, path)

    def fetch_file_link(
        self, uri: CraftUri, path: str, *, policy: FileLinkPolicy, allow_small: bool = False
    ) -> FileLink | None:
        """Obtain a fresh capability for a regular Git blob in the authorized commit."""
        selected = check_file_request(uri, path)
        snapshot, index = self._index(uri)
        controls = self.reader.entrypoint(snapshot, index, selected)
        manifest = inspect_manifest(controls.files.get(CRAFT_MANIFEST_FILENAME), selected)
        record = manifest.files.get(path)
        if record is None:
            raise NotFoundError("file is not part of the published revision", resource=Resource(kind=ResourceKind.FILE))
        if policy.prefers_inline(record.size, allow_small=allow_small):
            return None
        object_path = revision_root(uri.id, selected) + path
        repository = self.reader.repository
        entry = repository.file_entry(snapshot, object_path, record.size, record.size)
        oid = entry.get("sha")
        if (
            (entry["mode"] == "100755") != record.executable
            or not isinstance(oid, str)
            or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid)
        ):
            raise InvalidDataError(path, "Git blob identity or executable state differs from the published file")
        escaped_path = quote(object_path, safe="/")
        try:
            result = repository.api.request(f"{snapshot.repository}/contents/{escaped_path}?ref={snapshot.head}")
        except UnavailableError as exc:
            if exc.reason == ErrorReason.AUTHENTICATION_CHANGED:
                raise
            return None
        if (
            result.get("type") != "file"
            or result.get("sha") != oid
            or type(result.get("size")) is not int
            or result["size"] != record.size
        ):
            raise InvalidDataError(path, "download object differs from the pinned Git blob")
        url = result.get("download_url")
        if not isinstance(url, str):
            return None
        try:
            link = FileLink(path, url, uri, record.size)
        except InvalidDataError:
            return None
        return link if _pinned_download(url, repository.host, snapshot, escaped_path) else None


def _pinned_download(url: str, host: str, snapshot: Snapshot, escaped_path: str) -> bool:
    """Accept a provider URL for this repository, commit, and file."""
    address = urlsplit(url)
    raw_host = "raw.githubusercontent.com" if host == "github.com" else host
    if address.hostname != raw_host or address.port not in (None, 443):
        return False
    match address.path.split("/", 4):
        case ["", owner, repo, commit, path]:
            return (
                f"repos/{owner}/{repo}".lower() == snapshot.repository
                and commit == snapshot.head
                and path == escaped_path
                and all(key in {"token", "download"} for key, _ in parse_qsl(address.query, keep_blank_values=True))
            )
        case _:
            return False


class GitHubPublication:
    """Publish immutable revisions while preserving identity and publication history."""

    def __init__(self, writer: StoreWriter, checks: PublicationChecks) -> None:
        self.writer, self.checks = writer, checks

    def publish(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        """Create a Craft whose ID is unclaimed in the store."""
        with self.writer.reader.repository.api.write_scope():
            plan, settled = self._publication_plan(uri, files, source, None)
            return self.writer.change(uri, None, plan, publication=True, settled=settled)

    def update(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected_index_digest: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        """Select a revision only if the reviewed index digest still matches."""
        with self.writer.reader.repository.api.write_scope():
            plan, settled = self._publication_plan(uri, files, source, expected_index_digest)
            return self.writer.change(uri, expected_index_digest, plan, publication=True, settled=settled)

    def _publication_plan(
        self,
        uri: CraftUri,
        revision_files: RevisionFiles,
        source: CraftUri | None,
        expected: str | None,
    ) -> tuple[ChangePlan, Settled]:
        with confirmed_rejection():
            self.writer.reader.repository.check_store_uri(uri.store)
            prepared = self.checks.prepare(uri, revision_files, source)
        revision = prepared.revision
        selected = revision.digest
        metadata = revision.metadata.document()
        entries = [*metadata.get("evidence", []), *metadata.get("extensions", {}).values()]
        requires_scope = any(
            entry.get("allowed_audience", {}).get("scope") not in {None, "public"} for entry in entries
        )

        def audience(snapshot: Snapshot) -> Audience | None:
            return observe_audience(self.writer.reader.repository, snapshot) if requires_scope else None

        def settled(snapshot: Snapshot, existing: CraftIndex) -> bool:
            if not publication_settled(existing, revision, snapshot.actor, source, expected=expected):
                return False
            with submission():
                check_publication(revision, audience=audience(snapshot))
            snapshot = self.writer.reader.repository.publication_snapshot(snapshot, identity=uri.id)
            self.writer.reader.revision(snapshot, existing, selected)
            return True

        def plan(snapshot: Snapshot, existing: CraftIndex | None, stamp: str) -> ChangeResult:
            prefix = revision_root(uri.id, selected)
            retained = any(path.startswith(prefix) for path in snapshot.entries)
            index = self.checks.plan(
                uri,
                prepared,
                snapshot.actor,
                existing,
                stamp,
                read_metadata=partial(self.writer.reader.metadata, snapshot),
                read_revision=partial(self.writer.reader.revision, snapshot),
                retained=retained,
                audience=audience(snapshot),
            )
            files: dict[str, File | None] = (
                {} if retained else {prefix + file.path: file for file in revision_files.files}
            )
            return index, selected, files, catalog_summary(index, revision)

        return plan, settled


class GitHubLifecycle:
    """Change Craft deprecation or revision revocation with conditional writes."""

    def __init__(self, writer: StoreWriter) -> None:
        self.writer = writer

    def deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Set or clear deprecation on an unpinned Craft."""
        check_lifecycle_uri(uri, revision=False)
        return self._change(uri, state, expected_index_digest)

    def revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Set or clear revocation on a pinned revision."""
        check_lifecycle_uri(uri, revision=True)
        return self._change(uri, state, expected_index_digest)

    def delete(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str) -> DeleteResult:
        """Delete an unpinned Craft."""
        check_deletion_uri(uri)
        return self.writer.delete(uri, deletion, expected_index_digest)

    def delete_revision(
        self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str
    ) -> RevisionDeleteResult:
        """Delete a non-default revision's blobs."""
        prefix = revision_root(uri.id, uri.digest or "")

        def settled(_snapshot: Snapshot, existing: CraftIndex) -> bool:
            return revision_deletion_settled(uri, existing)

        def plan(snapshot: Snapshot, existing: CraftIndex | None, stamp: str) -> ChangeResult:
            if existing is None:
                raise NotFoundError("Craft is not published", resource=Resource(kind=ResourceKind.CRAFT))
            index = plan_revision_deletion(
                uri, existing, deletion, stamp, actor=snapshot.actor, store_identity=store_identity
            )
            return index, index.default_revision_digest, {}, None

        result = self.writer.change(uri, expected_index_digest, plan, purge_path=prefix, settled=settled)
        return RevisionDeleteResult(uri, result.index)

    def _change(self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected: str) -> MutationResult:
        def settled(snapshot: Snapshot, existing: CraftIndex) -> bool:
            return lifecycle_settled(uri, existing, state, actor=snapshot.actor)

        def plan(snapshot: Snapshot, existing: CraftIndex | None, stamp: str) -> ChangeResult:
            index, selected = plan_lifecycle(
                uri, existing, state, stamp, actor=snapshot.actor, store_identity=store_identity
            )
            return index, selected, {}, None

        return self.writer.change(uri, expected, plan, settled=settled)
