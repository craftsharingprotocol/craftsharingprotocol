"""Connect the verified client to registered Backend RPC 0.1 stdio adapters."""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import fields, replace
from functools import partial
from threading import Lock
from typing import cast

from csp_sdk.backend import (
    BackendAddressing,
    BackendOperations,
    CraftListPage,
    CraftListRequest,
    DeleteResult,
    DeletionChange,
    FetchContentResult,
    FetchResult,
    FileLink,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    ResolveResult,
    RevisionDeleteResult,
    SearchRequest,
    SearchResult,
    StoreCreateResult,
    StoreSearchHit,
    StoreSearchRequest,
)
from csp_sdk.backend.addressing import (
    accepts_prefix,
    identity_prefix_in_scope,
    in_scope,
    normalize_identity_prefix,
    scope_mismatch,
    validate_connection_scopes,
)
from csp_sdk.backend.audience import StoreAudience, validate_audience
from csp_sdk.backend.search import SkippedContent
from csp_sdk.backend.store import store_submission
from csp_sdk.client.client import Client
from csp_sdk.client.connections import Connection, Connections
from csp_sdk.client.state import IndexState
from csp_sdk.client.transport import RpcSession, StdioRegistration, StdioSession
from csp_sdk.errors import (
    InvalidParameterError,
    MissingRequiredMethodError,
    OperationError,
    ProtocolError,
    TransportError,
)
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri, exact_store
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    Manifest,
    RevisionFiles,
    check_path,
    digest,
    verify_file,
)
from csp_sdk.rpc._results import decode_store_create, decode_store_update
from csp_sdk.rpc.discovery import decode_discovery
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import (
    ASSET_RESPONSES,
    MAX_MESSAGE_BYTES,
    decode_asset_or_link,
    decode_craft_list,
    decode_deletion,
    decode_fetch,
    decode_fetch_content,
    decode_fetch_source,
    decode_mutation,
    decode_resolve,
    decode_revision_deletion,
    decode_search,
    decode_store_search,
    encode_craft_list,
    encode_publication,
    encode_search,
)

REQUIRED_METHODS = frozenset({Method.STORE_RESOLVE, Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH})


def _discover(session: StdioSession) -> set[str]:
    discovery = decode_discovery(session.request(Method.DISCOVER, {}))
    session.narrow_limits(discovery.limits)
    names = set(discovery.methods)
    if not names >= REQUIRED_METHODS:
        raise MissingRequiredMethodError("backend must support store resolution and craft retrieval")
    return names


def _store(session: RpcSession, store: StoreUri) -> None:
    session.registration.addressing.validate_store(store)


def rpc_whoami(session: RpcSession, store_uri_prefix: str) -> UserUri | None:
    """Return the acting identity for a prefix in the registered scope."""
    prefix = normalize_identity_prefix(store_uri_prefix)
    if not identity_prefix_in_scope(prefix, session.registration.addressing.scope):
        raise scope_mismatch()
    result = session.request(Method.WHOAMI, {"store_uri_prefix": prefix})
    if not isinstance(result, dict) or result.keys() != {"user_uri"}:
        raise InvalidDataError("auth/whoami", "expected a caller identity")
    return UserUri(result["user_uri"]) if result["user_uri"] is not None else None


class RpcResolution:
    """Resolve canonical store metadata and audience scope through a registered session."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Validate the registered store's complete metadata and audience scope."""
        _store(self._session, store)
        result = cast("dict", self._session.request(Method.STORE_RESOLVE, {"store_uri": str(store)}))
        metadata = decode_resolve(result)
        resolved = result["store"]
        audience = resolved.get("audience")
        return ResolveResult(
            metadata,
            None if audience is None else validate_audience(audience),
            resolved.get("browser_url"),
        )


class RpcRetrieval:
    """Obtain canonical metadata separately from the binding's revision response."""

    def __init__(self, session: RpcSession, *, download: Callable[[FileLink], bytes] | None = None) -> None:
        self._session = session
        self._download = download

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Retrieve every exact revision file for copying or publication."""
        result = self._session.request(Method.CRAFT_FETCH, {"craft_uri": str(uri)})
        files = RpcAssetRetrieval(self._session, download=self._download)
        return decode_fetch(
            result,
            uri,
            files.fetch_asset,
            read_files=files.fetch_assets if self._download is not None else None,
        )

    def fetch_source(self, uri: CraftUri) -> FetchResult:
        """Retrieve verified original control files without downloading assets."""
        result = self._session.request(Method.CRAFT_FETCH, {"craft_uri": str(uri)})
        return decode_fetch_source(result, uri)

    def fetch_content(self, uri: CraftUri) -> FetchContentResult:
        """Retrieve backend-verified content through one Fetch RPC."""
        result = self._session.request(Method.CRAFT_FETCH, {"craft_uri": str(uri)})
        return decode_fetch_content(result, uri)


class RpcAssetRetrieval:
    """Retrieve exact file bytes for verification against an accepted manifest."""

    def __init__(self, session: RpcSession, *, download: Callable[[FileLink], bytes] | None = None) -> None:
        self._session = session
        self._download = download

    def fetch_asset(self, uri: CraftUri, path: str, *, manifest: Manifest | None = None) -> File:
        """Read one exact file and verify any downloaded bytes against its pinned manifest."""
        if manifest is not None:
            if uri.digest != manifest.digest:
                raise InvalidParameterError("file retrieval requires the manifest's pinned revision")
            if path not in manifest.files:
                raise InvalidParameterError("requested file is absent from the integrity manifest")
        result = self._request_asset(uri, path, allow_link=self._download is not None)
        return self._file(result, path, manifest=manifest)

    def fetch_assets(self, uri: CraftUri, manifest: Manifest, paths: Iterable[str]) -> Iterator[File]:
        """Retrieve manifest members in order using conservative JSON frame budgets."""
        _store(self._session, uri.store)
        if uri.digest != manifest.digest:
            raise InvalidParameterError("file retrieval requires the manifest's pinned revision")
        if self._download is not None:
            # File links have no protocol URL-length bound for sizing a response batch.
            for path in paths:
                yield self.fetch_asset(uri, path, manifest=manifest)
            return
        limits = self._session.limits
        batch: list[dict[str, object]] = []
        size = sent = 2
        for path in paths:
            check_path(path)
            record = manifest.files[path]
            # JSON control characters can expand one byte to six ASCII bytes.
            address = 6 * (len(path.encode("utf-8")) + len(str(uri).encode("utf-8")))
            bound = 6 * record.size + address + 4096
            request = address + 256
            if batch and (
                len(batch) == limits.max_batch_items
                or size + bound >= MAX_MESSAGE_BYTES
                or sent + request >= limits.max_message_bytes
            ):
                yield from self._fetch_batch(uri, batch)
                batch, size, sent = [], 2, 2
            if bound >= MAX_MESSAGE_BYTES or request >= limits.max_message_bytes:
                yield self.fetch_asset(uri, path)
            else:
                batch.append({"craft_uri": str(uri), "path": path})
                size += bound
                sent += request
        if batch:
            yield from self._fetch_batch(uri, batch)

    def _fetch_batch(self, uri: CraftUri, params: list[dict[str, object]]) -> Iterator[File]:
        outcomes = self._session.request_batch(Method.CRAFT_ASSET_FETCH, params)
        for request, result in zip(params, outcomes, strict=True):
            if isinstance(result, OperationError):
                raise result
            path = str(request["path"])
            yield self._file(decode_asset_or_link(result, path, uri=uri), path)

    def _file(self, result: File | FileLink, path: str, *, manifest: Manifest | None = None) -> File:
        if isinstance(result, File):
            if manifest is None:
                return result
            content = result.content
        else:
            if self._download is None:
                raise InvalidParameterError("file download callback required for URL responses")
            if manifest is None:
                uri = result.craft_uri
                manifest = RpcRetrieval(self._session).fetch_content(uri).content.manifest
            record = manifest.files.get(path)
            if record is None:
                raise InvalidDataError(path, "download is absent from the verified manifest")
            if result.size != record.size:
                raise InvalidDataError(path, "download size differs from the verified manifest")
            content = self._download(result)
            if type(content) is not bytes or len(content) != record.size:
                raise InvalidDataError(path, "download byte size differs from file response")
        file = File(path, content, manifest.files[path].executable)
        verify_file(file, manifest)
        return file

    def fetch_asset_or_link(self, uri: CraftUri, path: str) -> File | FileLink:
        """Allow a download link and return the result without downloading."""
        return self._request_asset(uri, path, allow_link=True)

    def _request_asset(self, uri: CraftUri, path: str, *, allow_link: bool) -> File | FileLink:
        _store(self._session, uri.store)
        if uri.digest is None:
            raise InvalidParameterError("file retrieval requires a pinned revision")
        check_path(path)
        params: dict[str, object] = {"craft_uri": str(uri), "path": path}
        if allow_link:
            params["accept"] = list(ASSET_RESPONSES)
        result = self._session.request(Method.CRAFT_ASSET_FETCH, params)
        return decode_asset_or_link(result, path, uri=uri)


class _RpcPublication:
    """Marshal publication requests and preserve uncertainty through acknowledgement validation."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    @staticmethod
    def _params(uri: CraftUri, files: RevisionFiles, source: CraftUri | None) -> dict[str, object]:
        params: dict[str, object] = {
            "craft_uri": str(uri),
            **encode_publication(files),
            "expected_revision_digest": digest(files.get(CRAFT_MANIFEST_FILENAME).content),
        }
        if source is not None:
            params["source_craft_uri"] = str(source)
        return params

    def _write(self, method: str, uri: CraftUri, params: dict[str, object]) -> MutationResult:
        _store(self._session, uri.store)
        return _write(self._session, method, uri, params)


class RpcPublisher(_RpcPublication):
    """Marshal the publish operation."""

    def publish(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        """Publish one complete revision without automatically retrying."""
        return self._write(Method.CRAFT_PUBLISH, uri, self._params(uri, files, source))


class RpcUpdater(_RpcPublication):
    """Marshal the update operation."""

    def update(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected_index_digest: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        """Replace the default revision under the caller's reviewed index precondition."""
        params = self._params(uri, files, source)
        params["expected_index_digest"] = expected_index_digest
        return self._write(Method.CRAFT_UPDATE, uri, params)


def _write(
    session: RpcSession,
    method: str,
    uri: CraftUri,
    params: dict[str, object],
) -> MutationResult:
    result = session.request(method, params)
    try:
        acknowledged = decode_mutation(result, uri, publication=method in {Method.CRAFT_PUBLISH, Method.CRAFT_UPDATE})
        expected = params.get("expected_revision_digest")
        if expected is not None and acknowledged.index.default_revision_digest != expected:
            raise InvalidDataError(
                "rpc.index.default_revision_digest", "publication acknowledgement differs from the submitted revision"
            )
    except (CspError, OperationError, ValueError) as exc:
        session.close()
        raise TransportError("mutation acknowledgement failed validation") from exc
    return acknowledged


class _RpcLifecycle:
    """Set lifecycle state and verify acknowledgement before accepting local state."""

    def __init__(self, session: RpcSession, methods: set[str]) -> None:
        self._session = session
        self._methods = methods

    def _change(
        self, method: str, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected: str
    ) -> MutationResult:
        if method not in self._methods:
            raise MissingRequiredMethodError(f"backend does not advertise {method}")
        _store(self._session, uri.store)
        params: dict[str, object] = {
            "craft_uri": str(uri),
            "expected_index_digest": expected,
            **state.document(),
        }

        return _write(self._session, method, uri, params)


class RpcDeprecator(_RpcLifecycle):
    """Marshal the deprecate operation."""

    def deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Set or clear Craft deprecation."""
        method = Method.CRAFT_DEPRECATE if isinstance(state, LifecycleChange) else Method.CRAFT_UNDEPRECATE
        return self._change(method, uri, state, expected_index_digest)


class RpcRevoker(_RpcLifecycle):
    """Marshal the revoke operation."""

    def revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        """Set or clear pinned-revision revocation."""
        method = Method.REVISION_REVOKE if isinstance(state, LifecycleChange) else Method.REVISION_UNREVOKE
        return self._change(method, uri, state, expected_index_digest)


class RpcDeleter:
    """Marshal the Craft deletion and verify its acknowledgement."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def delete(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str) -> DeleteResult:
        """Delete an unpinned Craft under the caller's reviewed index precondition."""
        _store(self._session, uri.store)
        params: dict[str, object] = {
            "craft_uri": str(uri),
            **deletion.document(),
            "expected_index_digest": expected_index_digest,
        }
        result = self._session.request(Method.CRAFT_DELETE, params)
        try:
            return decode_deletion(result, uri)
        except (CspError, OperationError, ValueError) as exc:
            self._session.close()
            raise TransportError("deletion acknowledgement failed validation") from exc


class RpcRevisionDeleter:
    """Marshal the revision deletion and verify its acknowledgement."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def delete_revision(
        self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str
    ) -> RevisionDeleteResult:
        """Delete a pinned revision under the caller's reviewed index precondition."""
        _store(self._session, uri.store)
        params: dict[str, object] = {
            "craft_uri": str(uri),
            **deletion.document(),
            "expected_index_digest": expected_index_digest,
        }
        result = self._session.request(Method.REVISION_DELETE, params)
        try:
            return decode_revision_deletion(result, uri)
        except (CspError, OperationError, ValueError) as exc:
            self._session.close()
            raise TransportError("revision deletion acknowledgement failed validation") from exc


class RpcSearch:
    """Search only the locally registered scheme through the advertised operation."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def search(self, request: SearchRequest) -> SearchResult:
        """Return one standard page for verification by the same client facade."""
        for store in request.stores or ():
            _store(self._session, store)
        maximum = self._session.limits.max_uri_list_items
        if request.stores is not None and len(request.stores) > maximum:
            raise InvalidParameterError(f"Search names {len(request.stores)} stores. The maximum is {maximum}.")
        page = decode_search(self._session.request(Method.CRAFT_SEARCH, encode_search(request)))
        for hit in page.hits:
            _store(self._session, hit.craft.uri.store)
        for skipped in page.skipped:
            if isinstance(skipped, SkippedContent):
                _store(self._session, skipped.uri.store)
        for error in page.errors:
            if error.store is not None:
                _store(self._session, error.store)
        return page


class RpcCraftList:
    """List one registered store's catalog through the advertised operation."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def list_crafts(self, request: CraftListRequest) -> CraftListPage:
        """Return one page for verification by the same client facade."""
        _store(self._session, request.store)
        page = decode_craft_list(self._session.request(Method.CRAFT_LIST, encode_craft_list(request)))
        for entry in page.crafts:
            _store(self._session, entry.uri.store)
        return page


class RpcStoreSearch:
    """List candidates only through the trusted registration's advertised method."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def search_stores(self, request: StoreSearchRequest) -> tuple[StoreSearchHit, ...]:
        """Decode candidate locations under the registered scheme and requested bound."""
        addressing = self._session.registration.addressing
        params: dict[str, object] = {"limit": request.limit}
        if request.query is not None:
            params["query"] = {"text": request.query.text}
        if request.store_uri_prefix is not None:
            if not accepts_prefix(addressing, request.store_uri_prefix):
                raise scope_mismatch()
            params["store_uri_prefix"] = request.store_uri_prefix
        return decode_store_search(
            self._session.request(Method.STORE_SEARCH, params),
            request,
            addressing=addressing,
        )


class RpcStoreAdministration:
    """Marshal store operations through one trusted registration."""

    def __init__(self, session: RpcSession) -> None:
        self._session = session

    def create(self, store: StoreUri, metadata: bytes, store_audience: StoreAudience) -> StoreCreateResult:
        """Submit inline metadata and validate the created store acknowledgement."""
        _store(self._session, store)
        fields = store_submission(store, metadata)
        canonical_uri = fields.pop("uri")
        value = self._session.request(
            Method.STORE_CREATE,
            {
                "store_uri": canonical_uri,
                "metadata": fields,
                "audience": store_audience.model_dump(by_alias=True),
            },
        )
        try:
            created = decode_store_create(value)
        except Exception as exc:
            self._session.close()
            raise TransportError("store creation acknowledgement failed validation") from exc
        return created

    def update(self, store: StoreUri, metadata: bytes, expected: str) -> str:
        """Submit complete inline metadata with the caller's reviewed digest."""
        _store(self._session, store)
        fields = store_submission(store, metadata)
        canonical_uri = fields.pop("uri")
        value = self._session.request(
            Method.STORE_UPDATE,
            {
                "store_uri": canonical_uri,
                "metadata": fields,
                "expected_metadata_digest": expected,
            },
        )
        try:
            return decode_store_update(value)
        except (CspError, ValueError) as exc:
            self._session.close()
            raise TransportError("store update acknowledgement failed validation") from exc


def _operations(
    session: RpcSession, methods: set[str], download: Callable[[FileLink], bytes] | None = None
) -> BackendOperations:
    """Wire the advertised method set into backend operations over one session."""
    return BackendOperations(
        fetch=RpcRetrieval(session, download=download).fetch_source,
        fetch_content=RpcRetrieval(session, download=download).fetch_content,
        resolve=RpcResolution(session).resolve,
        whoami=partial(rpc_whoami, session) if Method.WHOAMI in methods else None,
        list_crafts=RpcCraftList(session).list_crafts if Method.CRAFT_LIST in methods else None,
        fetch_file=RpcAssetRetrieval(session, download=download).fetch_asset
        if Method.CRAFT_ASSET_FETCH in methods
        else None,
        fetch_files=RpcAssetRetrieval(session, download=download).fetch_assets
        if Method.CRAFT_ASSET_FETCH in methods
        else None,
        publish=RpcPublisher(session).publish if Method.CRAFT_PUBLISH in methods else None,
        update=RpcUpdater(session).update if Method.CRAFT_UPDATE in methods else None,
        deprecate=RpcDeprecator(session, methods).deprecate
        if methods & {Method.CRAFT_DEPRECATE, Method.CRAFT_UNDEPRECATE}
        else None,
        revoke=RpcRevoker(session, methods).revoke
        if methods & {Method.REVISION_REVOKE, Method.REVISION_UNREVOKE}
        else None,
        delete=RpcDeleter(session).delete if Method.CRAFT_DELETE in methods else None,
        delete_revision=(RpcRevisionDeleter(session).delete_revision if Method.REVISION_DELETE in methods else None),
        search=RpcSearch(session).search if Method.CRAFT_SEARCH in methods else None,
        search_stores=(RpcStoreSearch(session).search_stores if Method.STORE_SEARCH in methods else None),
        create_store=RpcStoreAdministration(session).create if Method.STORE_CREATE in methods else None,
        update_store=RpcStoreAdministration(session).update if Method.STORE_UPDATE in methods else None,
    )


class StdioBackend:
    """One discovered stdio session exposed as a `Backend`.

    `close` retires the session after an unverifiable write acknowledgement.
    `connect_stdio` registers it as the connection's `retire` callback. Manual
    compositions with `Connections` must register the same callback.
    """

    def __init__(
        self, session: StdioSession, methods: set[str], download: Callable[[FileLink], bytes] | None = None
    ) -> None:
        self.operations: BackendOperations = _operations(session, methods, download)
        self.addressing: BackendAddressing = session.registration.addressing
        self.close = session.close


@contextmanager
def open_stdio(
    registration: StdioRegistration,
    *,
    timeout: float = 30.0,
    download: Callable[[FileLink], bytes] | None = None,
) -> Iterator[StdioBackend]:
    """Discover a trusted backend and yield it for a client or `Connections`."""
    session = StdioSession(registration, timeout=timeout)
    try:
        yield StdioBackend(session, _discover(session), download)
    finally:
        session.close()


class _DeferredStdioBackend:
    """Open another credential session when its first operation is dispatched."""

    def __init__(
        self, addressing: BackendAddressing, start: Callable[[], StdioBackend], capabilities: BackendOperations
    ) -> None:
        self.addressing = addressing
        self._start = start
        self._capabilities = capabilities
        self._remote: StdioBackend | None = None
        self._lock = Lock()

    @property
    def operations(self) -> BackendOperations:
        with self._lock:
            if self._remote is None:
                remote = self._start()
                if any(
                    (getattr(remote.operations, field.name) is None)
                    != (getattr(self._capabilities, field.name) is None)
                    for field in fields(BackendOperations)
                ):
                    remote.close()
                    raise ProtocolError("credential sessions for the same registration advertised different operations")
                self._remote = remote
            return self._remote.operations

    def close(self) -> None:
        with self._lock:
            if self._remote is not None:
                self._remote.close()


def _credential_registrations(
    registrations: Mapping[str, StdioRegistration],
    store_commands: Mapping[StoreUri, tuple[str, ...]],
    initial_stores: Sequence[StoreUri],
) -> tuple[dict[StoreUri, tuple[str, StdioRegistration]], dict[str, StdioRegistration]]:
    """Validate store commands and choose which account supplies discovery for each registration."""

    def registration_name(store: StoreUri) -> str:
        name = next((name for name, item in registrations.items() if in_scope(store, item.addressing.scope)), None)
        if name is None:
            raise scope_mismatch()
        registrations[name].addressing.validate_store(store)
        return name

    credential_registrations = {}
    for raw_store, command in store_commands.items():
        store = exact_store(raw_store)
        if store in credential_registrations:
            raise ValueError("store has multiple credential commands")
        name = registration_name(store)
        original = registrations[name]
        credential_registrations[store] = (name, replace(original, command=command))
    preferred = {}
    for raw_store in initial_stores:
        name = registration_name(raw_store)
        _, registration = credential_registrations.get(exact_store(raw_store), (name, registrations[name]))
        preferred.setdefault(name, registration)
    return credential_registrations, preferred


@contextmanager
def connect_stdio(  # noqa: PLR0913
    registrations: Mapping[str, StdioRegistration],
    state: IndexState,
    *,
    timeout: float = 30.0,
    timeouts: Mapping[str, float] | None = None,
    trusted_stores: Sequence[StoreUri] = (),
    download: Callable[[FileLink], bytes] | Mapping[str, Callable[[FileLink], bytes]] | None = None,
    store_commands: Mapping[StoreUri, tuple[str, ...]] | None = None,
    initial_stores: Sequence[StoreUri] = (),
) -> Iterator[Client]:
    """Connect named stdio backends through one verified client.

    Scopes are checked before any command starts. A startup failure closes the
    sessions already opened. Per-name timeouts override the shared default.
    A downloader mapping enables URL retrieval only for the named registrations.
    Source traversal follows only the explicitly trusted stores.
    Credential sessions of a registration advertise the same operations. The first
    initial store on each registration selects its discovery session. Other
    credential sessions open on demand.
    """
    registrations = dict(registrations)
    validate_connection_scopes(registrations, addressing=lambda registration: registration.addressing)
    selected_timeouts = dict(timeouts or {})
    credential_registrations, preferred = _credential_registrations(registrations, store_commands or {}, initial_stores)
    with ExitStack() as stack:
        stack_lock = Lock()

        def start(name: str, registration: StdioRegistration) -> StdioBackend:
            with stack_lock:
                return stack.enter_context(
                    open_stdio(
                        registration,
                        timeout=selected_timeouts.get(name, timeout),
                        download=download.get(name) if isinstance(download, Mapping) else download,
                    )
                )

        sessions = {}
        advertised = {}
        for name, default in registrations.items():
            registration = preferred.get(name, default)
            remote = start(name, registration)
            sessions[name, registration.command] = Connection(backend=remote, retire=remote.close)
            advertised[name] = remote.operations

        def connection(name: str, registration: StdioRegistration) -> Connection:
            key = (name, registration.command)
            if key not in sessions:
                capabilities = advertised[name]
                backend = _DeferredStdioBackend(
                    registration.addressing, partial(start, name, registration), capabilities
                )
                sessions[key] = Connection(backend=backend, retire=backend.close, capabilities=capabilities)
            return sessions[key]

        connections = {name: connection(name, registration) for name, registration in registrations.items()}
        store_connections = {}
        for store, (name, registration) in credential_registrations.items():
            selected = connection(name, registration)
            if selected is not connections[name]:
                store_connections[store] = selected
        backend = Connections(connections, store_connections=store_connections)
        yield Client(backend, state, invalid_ack=backend.retire, trusted_stores=trusted_stores)
