"""Verified consumer facade over explicitly injected v0.1 operations."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Generic, TypeVar, overload
from warnings import warn

from csp_sdk.backend import (
    Backend,
    BackendAddressing,
    CraftListEntry,
    CraftListPage,
    CraftListRequest,
    DeleteResult,
    DeletionChange,
    FetchResult,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    ResolveResult,
    RevisionDeleteResult,
    SearchRequest,
    SearchResult,
    StoreCreateResult,
    StoreSearchHit,
    StoreSearchQuery,
    StoreSearchRequest,
)
from csp_sdk.backend.addressing import accepts_prefix, in_scope, scope_mismatch
from csp_sdk.backend.audience import StoreAudience, validate_audience
from csp_sdk.backend.contracts import validate_browser_url
from csp_sdk.backend.listing import DEFAULT_LIST_LIMIT, validate_list_page
from csp_sdk.backend.model_errors import submission, submitted
from csp_sdk.backend.operations import (
    CreateStore,
    DeleteCraft,
    DeleteRevision,
    Deprecate,
    Fetch,
    ListCrafts,
    Publish,
    Resolve,
    Revoke,
    Search,
    SearchStores,
    Update,
    UpdateStore,
)
from csp_sdk.backend.store import reviewed_store, store_submission, validate_store_create
from csp_sdk.backend.validation import (
    project_content,
    validate_content_projection,
    validate_content_result,
    validate_fetch_result,
    validate_search_result,
    validate_store_search,
)
from csp_sdk.client.state import IndexState, _ClientState
from csp_sdk.errors import (
    CspErrorCode,
    DeletedError,
    ErrorReason,
    InvalidParameterError,
    MissingRequiredMethodError,
    OperationError,
    PreconditionFailedError,
    ResourceKind,
    RevokedError,
    TransportError,
    UnsupportedRpcVersionError,
    UnsupportedSpecVersionError,
)
from csp_sdk.model import CraftIndex, Deprecation, Revocation, check_history, parse_index
from csp_sdk.model.errors import CspError, InvalidDataError, PublicationPolicyError
from csp_sdk.model.errors import UnsupportedSpecVersionError as UnsupportedStoredVersionError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, UserUri, craft_identity, exact_store
from csp_sdk.model.index import RevisionPublication, check_index_successor, check_tombstone_successor
from csp_sdk.model.publication import (
    check_first_publication,
    delete_revision,
    lifecycle_holds,
    prepare_revision,
    revision_deleted,
    selection_holds,
    set_lifecycle,
)
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    MAX_MANIFEST_BYTES,
    CraftContent,
    File,
    Manifest,
    RevisionFiles,
    VerifiedRevision,
    check_path,
    inspect_manifest,
    verify_file,
)
from csp_sdk.model.store import store_metadata_digest, store_metadata_uri

MAX_SOURCE_DEPTH = 32
_REVISION_RESOURCES = {
    ResourceKind.REVISION,
    ResourceKind.CRAFT_MANIFEST,
    ResourceKind.CRAFT_METADATA,
    ResourceKind.FILE,
}
T = TypeVar("T")
Content_co = TypeVar("Content_co", bound=CraftContent | VerifiedRevision, covariant=True)


@dataclass(frozen=True)
class FetchedCraft(Generic[Content_co]):
    """Craft content with locally observed publication and upstream state."""

    uri: CraftUri
    index: CraftIndex
    revision: Content_co
    upstream: str
    _state: _ClientState = field(repr=False, compare=False)
    upstream_reason: str | None = None
    browser_url: str | None = None

    @property
    def canonical_uri(self) -> CraftUri:
        """Identify this craft using its backend's store identity rules."""
        return craft_identity(self.uri, self._state.store_identity)

    @property
    def latest_index(self) -> CraftIndex:
        """Return the newest index accepted by this consumer for the Craft."""
        return self._state.get(self.uri.store, self.index.id) or self.index

    def _known_sources(self) -> Iterator[tuple[CraftUri, RevisionPublication | None]]:
        digest = self.revision.digest
        uri, index = replace(self.uri, digest=digest), self.latest_index
        visited = set()
        while self._state.store_identity(uri.store) not in visited:
            visited.add(self._state.store_identity(uri.store))
            record = index.revisions.get(digest) if index is not None else None
            yield uri, record
            source = record.source if record is not None else None
            if source is None or source.id != uri.id or source.digest != digest:
                return
            try:
                index = self._state.get(source.store, source.id)
            except (CspError, OperationError):
                return
            uri = source

    @property
    def revoked(self) -> bool:
        """Include known revocation of verified unchanged upstream copies."""
        return any(record is not None and record.revoked is not None for _, record in self._known_sources())

    @property
    def deleted(self) -> bool:
        """Include known deletion of this Craft, this revision, or a verified unchanged upstream copy."""
        return self.upstream == "deleted" or any(
            self._known_deletion(uri, record) for uri, record in self._known_sources()
        )

    def _known_deletion(self, uri: CraftUri, record: RevisionPublication | None) -> bool:
        return (record is not None and record.deleted is not None) or self._state.is_revision_deleted(uri)

    def for_use(self) -> Content_co:
        """Enforce known lifecycle state. Caller still owns trust, audit and execution policy."""
        records = tuple(self._known_sources())
        if self.upstream == "deleted" or any(self._known_deletion(uri, record) for uri, record in records):
            raise DeletedError("Craft or revision was deleted locally or through a verified unchanged source")
        if any(record is not None and record.revoked is not None for _, record in records):
            raise RevokedError("revision is revoked locally or through a verified unchanged source")
        if any(record is not None and self._state.is_incompatible(uri) for uri, record in records):
            raise UnsupportedSpecVersionError(
                "upgrade required to verify lifecycle state for this revision or a verified unchanged source"
            )
        if self.upstream == "unknown":
            warn("upstream state could not be verified; using the verified local revision", stacklevel=2)
        return self.revision


class Client:
    """Verify retrieval and optional operations through injected backend operations."""

    def __init__(
        self,
        backend: Backend,
        state: IndexState,
        *,
        invalid_ack: Callable[[], None] | None = None,
        trusted_stores: Sequence[StoreUri] = (),
    ) -> None:
        operations, addressing = backend.operations, backend.addressing
        self.store_resolver = StoreResolverClient(operations.resolve, addressing) if operations.resolve else None
        resolver = self.store_resolver
        bound_state = _ClientState(
            state,
            addressing,
            resolver.canonical_store if resolver else exact_store,
            resolver.known_store if resolver else exact_store,
        )
        self._fetch_operation = operations.fetch
        self._fetch_content_operation = operations.fetch_content
        self._fetch_file = operations.fetch_file
        self._fetch_files = operations.fetch_files
        self._whoami = operations.whoami
        self._state = bound_state
        self._trusted_stores = tuple(trusted_stores)
        self.publisher = (
            PublisherClient(operations.publish, bound_state, invalid_ack) if operations.publish is not None else None
        )
        self.updater = (
            UpdaterClient(operations.update, operations.fetch, bound_state, invalid_ack)
            if operations.update is not None
            else None
        )
        self.deprecator = (
            DeprecatorClient(operations.deprecate, operations.fetch, bound_state, invalid_ack)
            if operations.deprecate is not None
            else None
        )
        self.revoker = (
            RevokerClient(operations.revoke, operations.fetch, bound_state, invalid_ack)
            if operations.revoke is not None
            else None
        )
        self.deleter = (
            DeleterClient(operations.delete, operations.fetch, bound_state, invalid_ack)
            if operations.delete is not None
            else None
        )
        self.revision_deleter = (
            RevisionDeleterClient(operations.delete_revision, operations.fetch, bound_state, invalid_ack)
            if operations.delete_revision is not None
            else None
        )
        self.lister = (
            CraftListClient(operations.list_crafts, addressing, canonicalize=bound_state.canonicalize)
            if operations.list_crafts is not None
            else None
        )
        self.search = (
            SearchClient(operations.search, addressing=addressing, canonicalize=bound_state.canonicalize)
            if operations.search is not None
            else None
        )
        self.store_search = (
            StoreSearchClient(operations.search_stores, addressing=addressing)
            if operations.search_stores is not None
            else None
        )
        self.store_creator = (
            StoreCreatorClient(operations.create_store, addressing, invalid_ack, resolver)
            if operations.create_store
            else None
        )
        self.store_updater = (
            StoreUpdaterClient(operations.update_store, bound_state, invalid_ack) if operations.update_store else None
        )

    def whoami(self, store: StoreUri) -> UserUri | None:
        """Return the acting identity on the connection selected for this store."""
        self._state.validate_store(store)
        if self._whoami is None:
            raise MissingRequiredMethodError("backend does not advertise auth/whoami")
        actor = self._whoami(str(exact_store(store)))
        return UserUri(actor) if actor is not None else None

    def fetch(self, uri: CraftUri) -> FetchedCraft[VerifiedRevision]:
        """Retrieve the complete revision and inspect its accessible source chain."""
        return self._fetch(uri, set())

    def _trust_key(self, store: StoreUri) -> StoreUri:
        """Keep explicitly trusted stores outside this backend's address family as opaque keys."""
        try:
            return self._state.store_identity(store)
        except (CspError, OperationError):
            return exact_store(store)

    def fetch_content(
        self,
        uri: CraftUri,
        *,
        files: tuple[str, ...] = (),
        cached_file: Callable[[CraftUri, str, int], bytes | None] | None = None,
    ) -> FetchedCraft[CraftContent]:
        """Verify requested bytes, consulting cached_file with the pin, path, and maximum byte length."""
        for path in files:
            check_path(path)
        return self._fetch(uri, set(), files=files, cached_file=cached_file)

    def fetch_file(self, uri: CraftUri, path: str) -> File:
        """Fetch one manifest file at a pinned digest."""
        if self._fetch_file is None:
            raise MissingRequiredMethodError("backend does not advertise crafts/assets/fetch")
        return self._fetch_file(self._state.canonical_craft(uri), path)

    def fetch_files(self, uri: CraftUri, manifest: Manifest, paths: Sequence[str]) -> Iterator[File]:
        """Fetch manifest files at the manifest's pinned digest in request order."""
        if self._fetch_files is None:
            return (self.fetch_file(uri, path) for path in paths)
        return iter(self._fetch_files(self._state.canonical_craft(uri), manifest, paths))

    def _complete_files(self, uri: CraftUri, result: FetchResult) -> FetchResult:
        index, content = validate_content_result(uri, result, store_identity=self._state.store_identity)
        manifest = inspect_manifest(content.files.get(CRAFT_MANIFEST_FILENAME), content.digest)
        needed = set(manifest.files)
        found = {file.path: file for file in content.files.files}
        pinned = CraftUri(uri.store, index.id, content.digest)
        missing = sorted(needed - found.keys())
        for path, file in zip(missing, self.fetch_files(pinned, manifest, missing), strict=True):
            if file.path != path:
                raise InvalidDataError(path, "file response differs from request")
            found[path] = File(path, file.content, manifest.files[path].executable)
        return replace(result, files=RevisionFiles(tuple(found.values())))

    def _content(
        self,
        uri: CraftUri,
        files: tuple[str, ...],
        cached_file: Callable[[CraftUri, str, int], bytes | None] | None,
    ) -> tuple[CraftIndex, CraftContent, str | None]:
        identity = self._state.store_identity
        result = (
            self._fetch_content_operation(uri)
            if self._fetch_content_operation is not None
            else project_content(uri, self._fetch_operation(uri), store_identity=identity)
        )
        index, content = validate_content_projection(uri, result, store_identity=identity)
        needed = set(files)
        if not needed <= {*content.manifest.files, CRAFT_MANIFEST_FILENAME}:
            raise InvalidParameterError("requested file is absent from the integrity manifest")
        pinned = CraftUri(uri.store, uri.id, content.digest)
        supplied = {file.path: file for file in result.content.files.files}
        for path in sorted(needed - supplied.keys()):
            maximum = MAX_MANIFEST_BYTES if path == CRAFT_MANIFEST_FILENAME else content.manifest.files[path].size
            content_bytes = None if cached_file is None else cached_file(pinned, path, maximum)
            if content_bytes is not None:
                supplied[path] = File(path, content_bytes)
        remote = sorted(needed - supplied.keys() - {CRAFT_MANIFEST_FILENAME})
        fetched = self.fetch_files(pinned, content.manifest, remote)
        found = {}
        for path in sorted(needed):
            if path in supplied:
                file = supplied[path]
            elif path == CRAFT_MANIFEST_FILENAME:
                file = self.fetch_file(pinned, path)
            else:
                file = next(fetched)
            if file.path != path:
                raise InvalidDataError(path, "file response differs from request")
            if path == CRAFT_MANIFEST_FILENAME:
                if inspect_manifest(file, content.digest).document() != content.manifest.document():
                    raise InvalidDataError(path, "manifest projection differs from original")
            else:
                file = File(path, file.content, content.manifest.files[path].executable)
                verify_file(file, content.manifest)
            found[path] = file
        return index, replace(content, files=RevisionFiles(tuple(found.values()))), result.browser_url

    @overload
    def _fetch(
        self, uri: CraftUri, visited: set[tuple[str, str]], *, files: None = None
    ) -> FetchedCraft[VerifiedRevision]: ...

    @overload
    def _fetch(
        self,
        uri: CraftUri,
        visited: set[tuple[str, str]],
        *,
        files: tuple[str, ...],
        cached_file: Callable[[CraftUri, str, int], bytes | None] | None = None,
    ) -> FetchedCraft[CraftContent]: ...

    @overload
    def _fetch(
        self,
        uri: CraftUri,
        visited: set[tuple[str, str]],
        *,
        files: tuple[str, ...] | None,
        cached_file: Callable[[CraftUri, str, int], bytes | None] | None = None,
    ) -> FetchedCraft[CraftContent | VerifiedRevision]: ...

    def _fetch(
        self,
        uri: CraftUri,
        visited: set[tuple[str, str]],
        *,
        files: tuple[str, ...] | None = None,
        cached_file: Callable[[CraftUri, str, int], bytes | None] | None = None,
    ) -> FetchedCraft[CraftContent | VerifiedRevision]:
        try:
            uri = self._state.canonical_craft(uri)
            version_token = self._state.version_token(uri)
            index, revision, browser_url = self._retrieve(uri, files, cached_file)
        except (UnsupportedSpecVersionError, UnsupportedStoredVersionError, UnsupportedRpcVersionError) as exc:
            if exc.resource is None or exc.resource.kind not in _REVISION_RESOURCES:
                self._state.mark_incompatible(replace(uri, digest=None))
            elif uri.digest is not None:
                self._state.mark_incompatible(uri)
            raise
        selected = revision.digest
        pair = (str(self._state.store_identity(uri.store)), selected)
        source = index.revisions[selected].source
        status, reason = "clear", None
        if source is not None:
            if self._trust_key(source.store) not in {self._trust_key(store) for store in self._trusted_stores}:
                status, reason = "unknown", "source store requires user approval"
            elif pair in visited or len(visited) + 1 >= MAX_SOURCE_DEPTH:
                status, reason = "unknown", "source cycle or traversal limit"
            else:
                status, reason = self._upstream(source, revision, visited | {pair}, files)
        self._state.accept_fetched(replace(uri, digest=selected), index, version_token)
        return FetchedCraft(uri, index, revision, status, self._state, reason, browser_url)

    def _retrieve(
        self,
        uri: CraftUri,
        files: tuple[str, ...] | None,
        cached_file: Callable[[CraftUri, str, int], bytes | None] | None,
    ) -> tuple[CraftIndex, CraftContent | VerifiedRevision, str | None]:
        """Verify one store's response, remembering a deletion it reports."""
        try:
            if files is None:
                response = self._complete_files(uri, self._fetch_operation(uri))
                index, revision = validate_fetch_result(uri, response, store_identity=self._state.store_identity)
                return index, revision, response.browser_url
            return self._content(uri, files, cached_file)
        except DeletedError as exc:
            revision = exc.resource is not None and exc.resource.kind == ResourceKind.REVISION
            if not revision:
                self._state.mark_deleted(uri.store, uri.id)
            elif uri.digest is not None:
                self._state.mark_revision_deleted(uri)
            raise

    def _upstream(
        self,
        source: CraftUri,
        revision: CraftContent | VerifiedRevision,
        visited: set[tuple[str, str]],
        files: tuple[str, ...] | None,
    ) -> tuple[str, str | None]:
        """Return the lifecycle status a verified unchanged source imposes on this revision."""
        selected = revision.digest
        try:
            upstream = self._fetch(source, visited, files=None if files is None else ())
        except DeletedError as exc:
            return ("deleted" if source.digest == selected else "clear"), exc.code
        except (OperationError, CspError) as exc:
            return "unknown", exc.code
        if upstream.revision.metadata.id != revision.metadata.id:
            raise InvalidDataError("source", "source identity differs")
        if upstream.revision.digest != selected:
            check_history(upstream.revision.metadata, revision.metadata, upstream.revision.digest)
            return "clear", None
        status = upstream.upstream
        if status not in ("unknown", "deleted") and upstream.revoked:
            status = "revoked"
        return status, upstream.upstream_reason


def _invoke_mutation(action: Callable[[], T], invalid_ack: Callable[[], None] | None) -> T:
    try:
        return action()
    except PublicationPolicyError as exc:
        raise submitted(exc) from exc
    except OperationError:
        raise
    except Exception as exc:
        if invalid_ack is not None:
            invalid_ack()
        raise TransportError("backend mutation returned no result") from exc


@contextmanager
def _acknowledgement(invalid_ack: Callable[[], None] | None) -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        if invalid_ack is not None:
            invalid_ack()
        raise TransportError("mutation acknowledgement failed validation") from exc


def _verify(index: CraftIndex, reviewed: CraftIndex, applied: Callable[[], None], *, holds: bool) -> None:
    """Accept the change applied to the reviewed index, or the current state of an idempotent retry.

    A backend answers a request whose intended result already holds with the current index unchanged.
    That index must hold the intended result and must not roll back the reviewed state.
    """
    try:
        applied()
    except CspError:
        if not holds:
            raise
        check_index_successor(reviewed, index)


class StoreResolverClient:
    """Verify canonical store identities within the connected credential context."""

    def __init__(self, resolve: Resolve, addressing: BackendAddressing) -> None:
        self._resolve, self._addressing = resolve, addressing
        self._known: dict[StoreUri, StoreUri] = {}
        self._lock = Lock()

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Read current metadata and confirm a changed address once."""
        store = exact_store(store)
        result = self._read(store)
        canonical = result.store_uri
        if canonical != store:
            result = self._read(canonical)
            if result.store_uri != canonical:
                raise InvalidDataError("stores/resolve", "canonical URI changed on confirmation")
        with self._lock:
            for key in (store, canonical):
                if self._known.get(key, canonical) != canonical:
                    raise InvalidDataError("stores/resolve", "verified store identity changed")
            self._known.update({store: canonical, canonical: canonical})
        return result

    def _read(self, store: StoreUri) -> ResolveResult:
        self._addressing.validate_store(store)
        result = self._resolve(store)
        if not in_scope(result.store_uri, self._addressing.scope):
            raise InvalidDataError("stores/resolve", "canonical URI is outside the selected registration")
        if result.store_audience is not None:
            validate_audience(result.store_audience)
        validate_browser_url(result.browser_url, result.store_uri)
        return result

    def canonical_store(self, store: StoreUri) -> StoreUri:
        """Resolve a store the first time the client needs its identity."""
        store = exact_store(store)
        with self._lock:
            canonical = self._known.get(store)
        return self.resolve(store).store_uri if canonical is None else canonical

    def known_store(self, store: StoreUri) -> StoreUri:
        """Use an already verified identity for local lookups."""
        store = exact_store(store)
        with self._lock:
            return self._known.get(store, store)


class StoreCreatorClient:
    """Validate store submissions and creation acknowledgements."""

    def __init__(
        self,
        operation: CreateStore,
        addressing: BackendAddressing,
        invalid_ack: Callable[[], None] | None,
        resolver: StoreResolverClient | None = None,
    ) -> None:
        self._operation, self._addressing, self._invalid_ack = operation, addressing, invalid_ack
        self._resolver = resolver

    def create(self, store: StoreUri, metadata: bytes, store_audience: StoreAudience) -> StoreCreateResult:
        """Create once without retrying the backend mutation."""
        self._addressing.validate_store(store)
        store = exact_store(store)
        store_submission(store, metadata)
        validate_audience(store_audience)
        result = _invoke_mutation(lambda: self._operation(store, metadata, store_audience), self._invalid_ack)
        with _acknowledgement(self._invalid_ack):
            canonical = store
            if result.store_uri != store and self._resolver is not None:
                canonical = self._resolver.resolve(store).store_uri
            validate_store_create(result, canonical, metadata, store_audience)
        return result


class StoreUpdaterClient:
    """Replace canonical store bytes under a reviewed metadata precondition."""

    def __init__(self, operation: UpdateStore, state: _ClientState, invalid_ack: Callable[[], None] | None) -> None:
        self._operation, self._state, self._invalid_ack = operation, state, invalid_ack

    def update(self, store: StoreUri, metadata: bytes, expected_store_metadata_digest: str) -> str:
        """Validate input before writing and require a successful acknowledgement."""
        self._state.validate_store(store)
        reviewed_store(expected_store_metadata_digest)
        with submission():
            store_metadata_uri(metadata)
            submitted_digest = store_metadata_digest(metadata)
        store = self._state.canonicalize(store)
        store_submission(store, metadata)
        result = _invoke_mutation(
            lambda: self._operation(store, metadata, expected_store_metadata_digest), self._invalid_ack
        )
        with _acknowledgement(self._invalid_ack):
            if result != submitted_digest:
                raise InvalidDataError("store update", "invalid mutation acknowledgement")
        return result


def _validated_mutation(
    result: MutationResult,
    uri: CraftUri,
    *,
    submitted_digest: str | None = None,
    store_identity: StoreIdentity = exact_store,
) -> MutationResult:
    if craft_identity(result.uri, store_identity) != craft_identity(uri, store_identity):
        raise InvalidDataError("mutation.uri", "response identity differs from request")
    index = parse_index(result.index.raw, uri.store, uri.id, store_identity=store_identity)
    if result.revision not in index.revisions or (
        submitted_digest and (result.revision != submitted_digest or index.default_revision_digest != submitted_digest)
    ):
        raise InvalidDataError("mutation.revision", "response does not select the submitted revision")
    return MutationResult(uri, result.revision, index, validate_browser_url(result.browser_url, uri.store))


def _changed(index: CraftIndex, expected: str) -> None:
    if index.digest == expected:
        raise InvalidDataError("index_digest", "mutation did not change the reviewed index state")


def _input(
    uri: CraftUri, files: RevisionFiles, source: CraftUri | None, store_identity: StoreIdentity
) -> VerifiedRevision:
    if uri.digest is not None:
        raise InvalidParameterError("publication requires an unpinned CraftUri")
    with submission():
        revision = prepare_revision(files, uri.id)
    if source and (
        source.digest is None or source.id != uri.id or store_identity(source.store) == store_identity(uri.store)
    ):
        raise InvalidParameterError("source must pin the same ID in another store")
    return revision


def _reviewed(
    fetch: Fetch,
    state: _ClientState,
    uri: CraftUri,
    expected: str,
    settled: Callable[[CraftIndex], bool] | None = None,
) -> CraftIndex:
    """Return the reviewed index, failing before the write when it is no longer current.

    A current index that already holds the intended result is sent anyway, so the backend
    answers an identical retry with success.
    """
    known = previous = state.get(uri.store, uri.id)
    if previous is None or previous.digest != expected:
        try:
            fetched = fetch(uri)
        except RevokedError as failure:
            if uri.digest is not None or failure.details.default_revision_digest is None:
                raise
            uri = CraftUri(uri.store, uri.id, failure.details.default_revision_digest)
            fetched = fetch(uri)
        previous, _ = validate_content_result(uri, fetched, store_identity=state.store_identity)
    if known is not None:
        check_index_successor(known, previous)
    if previous.digest != expected and (settled is None or not settled(previous)):
        raise PreconditionFailedError("reviewed index is no longer current", parameter="/expected_index_digest")
    return previous


def _verify_source(state: _ClientState, source: CraftUri | None) -> None:
    """Verify source identity when its store is served by this client."""
    if source is None:
        return
    try:
        state.validate_store(source.store)
        state.canonicalize(source.store)
    except OperationError as exc:
        if exc.reason != ErrorReason.BACKEND_SCOPE_MISMATCH and exc.code not in (
            CspErrorCode.NOT_FOUND,
            CspErrorCode.PERMISSION_DENIED,
        ):
            raise


def _check_update(index: CraftIndex, previous: CraftIndex, revision: VerifiedRevision) -> None:
    if index.deprecated != previous.deprecated or set(index.revisions) != {*previous.revisions, revision.digest}:
        raise InvalidDataError("index", "update changed state outside the submitted revision")
    if revision.digest not in previous.revisions and index.revisions[revision.digest].revoked is not None:
        raise InvalidDataError("revisions", "update returned invalid publication state for the new revision")


def _check_lifecycle(index: CraftIndex, previous: CraftIndex, uri: CraftUri, store_identity: StoreIdentity) -> None:
    lifecycle = index.deprecated if uri.digest is None else index.revisions[uri.digest].revoked
    expected = set_lifecycle(previous, uri, lifecycle, index.updated_at, store_identity=store_identity)
    if replace(expected, raw=index.raw) != index:
        raise InvalidDataError("index", "lifecycle operation changed unrelated index state")


def _check_publication(result: MutationResult, source: CraftUri | None, previous: CraftIndex | None = None) -> None:
    actual = result.index.revisions[result.revision]
    if previous is not None:
        if result.index.updated_at <= previous.updated_at:
            raise InvalidDataError("updated_at", "publication did not advance the reviewed index timestamp")
        if any(result.index.revisions.get(digest) != record for digest, record in previous.revisions.items()):
            raise InvalidDataError("index", "acknowledgement changed retained publication history")
    if (previous is None or result.revision not in previous.revisions) and actual.source != source:
        raise InvalidDataError("index", "acknowledgement differs from the requested or retained publication")


class PublisherClient:
    """Verify publication inputs and results without retrying writes."""

    def __init__(self, operation: Publish, state: _ClientState, invalid_ack: Callable[[], None] | None = None) -> None:
        self._operation, self._state = operation, state
        self._invalid_ack = invalid_ack

    def publish(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        """Validate the first revision and the backend's selected digest."""
        uri = self._state.canonical_craft(uri)
        _verify_source(self._state, source)
        revision = _input(uri, files, source, self._state.store_identity)
        result = _invoke_mutation(
            lambda: self._operation(uri, files, source),
            self._invalid_ack,
        )
        with _acknowledgement(self._invalid_ack):
            result = _validated_mutation(
                result, uri, submitted_digest=revision.digest, store_identity=self._state.store_identity
            )
            check_first_publication(uri.store, result.index, revision, source)
            self._state.accept(uri.store, result.index)
            return result


class UpdaterClient:
    """Verify update inputs and acknowledgements."""

    def __init__(
        self, operation: Update, fetch: Fetch, state: _ClientState, invalid_ack: Callable[[], None] | None = None
    ) -> None:
        self._operation, self._fetch, self._state = operation, fetch, state
        self._invalid_ack = invalid_ack

    def update(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected_index_digest: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        """Validate a replacement revision and require it as the default revision of the result."""
        uri = self._state.canonical_craft(uri)
        _verify_source(self._state, source)
        revision = _input(uri, files, source, self._state.store_identity)
        previous = _reviewed(
            self._fetch,
            self._state,
            uri,
            expected_index_digest,
            lambda index: selection_holds(index, revision),
        )
        result = _invoke_mutation(
            lambda: self._operation(uri, files, expected_index_digest, source),
            self._invalid_ack,
        )
        with _acknowledgement(self._invalid_ack):
            result = _validated_mutation(
                result, uri, submitted_digest=revision.digest, store_identity=self._state.store_identity
            )

            def applied() -> None:
                _changed(result.index, expected_index_digest)
                _check_publication(result, source, previous)
                _check_update(result.index, previous, revision)

            _verify(result.index, previous, applied, holds=selection_holds(result.index, revision))
            self._state.accept(uri.store, result.index)
            return result


def _lifecycle_matches(
    actual: Deprecation | Revocation | None, requested: LifecycleChange | LifecycleClear, stamp: str
) -> bool:
    if isinstance(requested, LifecycleClear):
        return actual is None
    if actual is None:
        return False
    return actual.document() == {"at": stamp, "by": actual.by, **requested.document()}


def _requested(state: LifecycleChange | LifecycleClear) -> dict | None:
    return state.document() if isinstance(state, LifecycleChange) else None


class DeprecatorClient:
    """Verify lifecycle results before accepting them into consumer state."""

    def __init__(
        self, operation: Deprecate, fetch: Fetch, state: _ClientState, invalid_ack: Callable[[], None] | None = None
    ) -> None:
        self._operation, self._fetch, self._state = operation, fetch, state
        self._invalid_ack = invalid_ack

    def deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Require an unpinned Craft and the requested deprecation in the result."""
        if uri.digest is not None:
            raise InvalidParameterError("deprecate requires an unpinned CraftUri")
        uri = self._state.canonical_craft(uri)
        reviewed = _reviewed(
            self._fetch,
            self._state,
            uri,
            expected_index_digest,
            lambda index: lifecycle_holds(index, uri, _requested(state)),
        )
        response = _invoke_mutation(lambda: self._operation(uri, state, expected_index_digest), self._invalid_ack)
        with _acknowledgement(self._invalid_ack):
            result = _validated_mutation(response, uri, store_identity=self._state.store_identity)
            if result.revision != result.index.default_revision_digest:
                raise InvalidDataError("deprecated", "response does not select the default revision")

            def applied() -> None:
                _changed(result.index, expected_index_digest)
                if not _lifecycle_matches(result.index.deprecated, state, result.index.updated_at):
                    raise InvalidDataError("deprecated", "response does not apply requested lifecycle state")
                _check_lifecycle(result.index, reviewed, uri, self._state.store_identity)

            _verify(result.index, reviewed, applied, holds=lifecycle_holds(result.index, uri, _requested(state)))
            self._state.accept(uri.store, result.index)
            return result


class RevokerClient:
    """Verify revoke inputs and acknowledgements."""

    def __init__(
        self, operation: Revoke, fetch: Fetch, state: _ClientState, invalid_ack: Callable[[], None] | None = None
    ) -> None:
        self._operation, self._fetch, self._state = operation, fetch, state
        self._invalid_ack = invalid_ack

    def revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Require a pinned revision and the requested revocation in the result."""
        if uri.digest is None:
            raise InvalidParameterError("revoke requires a pinned CraftUri")
        uri = self._state.canonical_craft(uri)
        reviewed = _reviewed(
            self._fetch,
            self._state,
            uri,
            expected_index_digest,
            lambda index: lifecycle_holds(index, uri, _requested(state)),
        )
        response = _invoke_mutation(lambda: self._operation(uri, state, expected_index_digest), self._invalid_ack)
        with _acknowledgement(self._invalid_ack):
            result = _validated_mutation(response, uri, store_identity=self._state.store_identity)
            if result.revision != uri.digest:
                raise InvalidDataError("revoked", "response does not select the requested revision")

            def applied() -> None:
                _changed(result.index, expected_index_digest)
                if not _lifecycle_matches(
                    result.index.revisions[result.revision].revoked, state, result.index.updated_at
                ):
                    raise InvalidDataError("revoked", "response does not apply requested lifecycle state")
                _check_lifecycle(result.index, reviewed, uri, self._state.store_identity)

            _verify(result.index, reviewed, applied, holds=lifecycle_holds(result.index, uri, _requested(state)))
            self._state.accept(uri.store, result.index)
            return result


class DeleterClient:
    """Verify deletion inputs and acknowledgements before recording the deletion locally."""

    def __init__(
        self, operation: DeleteCraft, fetch: Fetch, state: _ClientState, invalid_ack: Callable[[], None] | None = None
    ) -> None:
        self._operation, self._fetch, self._state = operation, fetch, state
        self._invalid_ack = invalid_ack

    def delete(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str) -> DeleteResult:
        """Require an unpinned Craft, then a tombstone that replaces the reviewed index.

        A Craft already deleted is sent anyway, so the backend answers an identical retry with its tombstone.
        """
        if uri.digest is not None:
            raise InvalidParameterError("delete requires an unpinned CraftUri")
        uri = self._state.canonical_craft(uri)
        reviewed: CraftIndex | None
        try:
            reviewed = _reviewed(self._fetch, self._state, uri, expected_index_digest)
        except DeletedError as exc:
            if exc.resource is not None and exc.resource.kind == ResourceKind.REVISION:
                raise
            reviewed = None
        response = _invoke_mutation(lambda: self._operation(uri, deletion, expected_index_digest), self._invalid_ack)
        with _acknowledgement(self._invalid_ack):
            identity = self._state.store_identity
            tombstone = response.index
            if craft_identity(response.uri, identity) != craft_identity(uri, identity) or tombstone.id != uri.id:
                raise InvalidDataError("index", "response identity differs from request")
            if reviewed is not None:
                check_tombstone_successor(reviewed, tombstone)
            self._state.mark_deleted(uri.store, uri.id)
            return response


class RevisionDeleterClient:
    """Verify revision deletion inputs and acknowledgements before accepting the new index."""

    def __init__(
        self,
        operation: DeleteRevision,
        fetch: Fetch,
        state: _ClientState,
        invalid_ack: Callable[[], None] | None = None,
    ) -> None:
        self._operation, self._fetch, self._state = operation, fetch, state
        self._invalid_ack = invalid_ack

    def delete_revision(
        self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str
    ) -> RevisionDeleteResult:
        """Require a pinned revision, then an index that deletes only that revision.

        A revision already deleted is sent anyway, so the backend answers an identical retry with the current index.
        """
        digest = uri.digest
        if digest is None:
            raise InvalidParameterError("revision deletion requires a pinned CraftUri")
        uri = self._state.canonical_craft(uri)
        try:
            reviewed = _reviewed(self._fetch, self._state, uri, expected_index_digest)
        except DeletedError as exc:
            if exc.resource is None or exc.resource.kind != ResourceKind.REVISION:
                raise
            reviewed = _reviewed(
                self._fetch,
                self._state,
                CraftUri(uri.store, uri.id),
                expected_index_digest,
                lambda index: revision_deleted(index, uri),
            )
        response = _invoke_mutation(lambda: self._operation(uri, deletion, expected_index_digest), self._invalid_ack)
        with _acknowledgement(self._invalid_ack):
            identity = self._state.store_identity
            index = response.index
            if craft_identity(response.uri, identity) != craft_identity(uri, identity) or index.id != uri.id:
                raise InvalidDataError("index", "response identity differs from request")
            record = index.revisions.get(digest)
            if record is None or record.deleted is None:
                raise InvalidDataError("deleted", "response does not delete the requested revision")
            deleted = record.deleted

            def applied() -> None:
                if deleted.reason != deletion.reason:
                    raise InvalidDataError("deleted", "response does not apply the requested deletion")
                expected = delete_revision(reviewed, uri, deleted, store_identity=identity)
                if replace(expected, raw=index.raw) != index:
                    raise InvalidDataError("index", "revision deletion changed unrelated index state")

            _verify(index, reviewed, applied, holds=True)
            self._state.accept(uri.store, index)
            return response


class CraftListClient:
    """Validate catalog pages and follow cursors across pages."""

    def __init__(
        self,
        operation: ListCrafts,
        addressing: BackendAddressing | None = None,
        *,
        canonicalize: StoreIdentity = exact_store,
    ) -> None:
        self._operation, self._addressing = operation, addressing
        self._canonicalize = canonicalize

    def list(self, request: CraftListRequest) -> CraftListPage:
        """Return one validated page of Craft entries."""
        if self._addressing is not None:
            self._addressing.validate_store(request.store)
        canonical = replace(request, store=self._canonicalize(request.store))
        return validate_list_page(canonical, self._operation(canonical))

    def iterate(self, store: StoreUri, *, limit: int = DEFAULT_LIST_LIMIT) -> Iterator[CraftListEntry]:
        """Yield every Craft from one snapshot, propagating cursor expiration to the caller."""
        cursor, last, seen = None, None, set()
        while True:
            page = self.list(CraftListRequest(store, cursor=cursor, limit=limit))
            if page.crafts and last is not None and page.crafts[0].order_key <= last:
                raise InvalidDataError("crafts/list", "pages must continue in ascending (name, ID) order")
            for entry in page.crafts:
                if entry.uri.id in seen:
                    raise InvalidDataError("crafts/list", "pages must contain unique Craft IDs")
                seen.add(entry.uri.id)
                last = entry.order_key
                yield entry
            if page.next_cursor is None:
                return
            cursor = page.next_cursor


class StoreSearchClient:
    """Search or browse bounded store candidates without accepting identity or trust."""

    def __init__(
        self,
        operation: SearchStores,
        *,
        addressing: BackendAddressing | None = None,
    ) -> None:
        self._operation, self._addressing = operation, addressing

    def search(
        self, *, query: StoreSearchQuery | None = None, limit: int = 100, store_uri_prefix: str | None = None
    ) -> tuple[StoreSearchHit, ...]:
        """Return candidate locations that still require canonical resolution."""
        request = StoreSearchRequest(limit, store_uri_prefix, query)
        if (
            self._addressing is not None
            and store_uri_prefix is not None
            and not accepts_prefix(self._addressing, store_uri_prefix)
        ):
            raise scope_mismatch()
        return validate_store_search(request, self._operation(request), addressing=self._addressing)


class SearchClient:
    """Validate search identity, coverage, scope and query evidence."""

    def __init__(
        self,
        operation: Search,
        *,
        addressing: BackendAddressing | None = None,
        canonicalize: StoreIdentity = exact_store,
    ) -> None:
        self._operation, self._addressing = operation, addressing
        self._canonicalize = canonicalize

    def search(self, request: SearchRequest) -> SearchResult:
        """Apply identical consumer checks to in-process and RPC results."""
        if self._addressing is not None:
            for store in request.stores or ():
                self._addressing.validate_store(store)
        if request.stores is not None:
            request = replace(
                request, stores=tuple(dict.fromkeys(self._search_store(store) for store in request.stores))
            )
        return validate_search_result(request, self._operation(request), addressing=self._addressing)

    def _search_store(self, store: StoreUri) -> StoreUri:
        try:
            return self._canonicalize(store)
        except OperationError as exc:
            if exc.code not in (
                CspErrorCode.NOT_FOUND,
                CspErrorCode.PERMISSION_DENIED,
                CspErrorCode.INVALID_STORED_DATA,
                CspErrorCode.UNAVAILABLE,
            ):
                raise
            return store
