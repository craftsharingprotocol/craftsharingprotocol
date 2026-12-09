"""Route stores across named backend connections from trusted local configuration."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TypeVar, cast

from csp_sdk.backend import (
    Backend,
    BackendAddressing,
    BackendOperations,
    CraftListPage,
    CraftListRequest,
    DeleteResult,
    DeletionChange,
    FetchContentResult,
    FetchFile,
    FetchResult,
    FileLink,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    Resolve,
    ResolveResult,
    RevisionDeleteResult,
    SearchFailure,
    SearchRequest,
    SearchResult,
    StoreCreateResult,
    StoreSearchHit,
    StoreSearchRequest,
)
from csp_sdk.backend.addressing import (
    accepts_prefix,
    canonical_scope,
    identity_prefix_in_scope,
    in_scope,
    normalize_identity_prefix,
    scope_mismatch,
    validate_connection_scopes,
)
from csp_sdk.backend.audience import StoreAudience
from csp_sdk.backend.model_errors import confirmed_rejection
from csp_sdk.backend.search import SearchAccumulator
from csp_sdk.backend.validation import project_content, validate_search_result, validate_store_search
from csp_sdk.errors import (
    ErrorReason,
    InvalidParameterError,
    OperationError,
    ReadOnlyError,
    Resource,
    ResourceKind,
    UnavailableError,
)
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, exact_store
from csp_sdk.model.revision import File, Manifest, RevisionFiles

T = TypeVar("T")
ConnectionKey = str | int


@dataclass(frozen=True, kw_only=True)
class Connection:
    """One configured backend and its credential context.

    `retire` ends the backend's session after a write whose outcome the client
    cannot verify, for example the `close` of a stdio backend.
    `capabilities` describes the operations of a session that opens on demand.
    """

    backend: Backend
    retire: Callable[[], None] | None = None
    capabilities: BackendOperations | None = None


class Connections:
    """Implement `Backend` by routing each store to exactly one named connection.

    Scopes must be disjoint, so routing needs no I/O and never guesses.
    A routed call never retries on another connection. A write routed to a
    connection without that operation is a confirmed `ReadOnly` rejection.
    """

    def __init__(
        self, connections: Mapping[str, Connection], *, store_connections: Mapping[StoreUri, Connection] | None = None
    ) -> None:
        validate_connection_scopes(connections, addressing=lambda connection: connection.backend.addressing)
        self._connections = dict[ConnectionKey, Connection](connections.items())
        self._schemes: set[str] = set()
        self._routes: dict[str | StoreUri, str] = {}
        for name, connection in sorted(connections.items()):
            self._register(name, connection)
        self._names = tuple(sorted(connections))
        self._store_connections: dict[StoreUri, ConnectionKey] = {}
        credential_keys: dict[int, int] = {}
        for raw_store, connection in sorted((store_connections or {}).items()):
            store = exact_store(raw_store)
            if store in self._store_connections:
                raise ValueError("store has multiple credential connections")
            primary = self._addressing(self._route(store))
            if connection.backend.addressing.scope != primary.scope:
                raise ValueError("store credential must use its registered backend's scope")
            connection.backend.addressing.validate_store(store)
            key = credential_keys.setdefault(id(connection), len(credential_keys))
            self._store_connections[store] = key
            self._connections[key] = connection
        self._scope: ContextVar[tuple[ExitStack, set[ConnectionKey]] | None] = ContextVar(
            "connections_scope", default=None
        )
        self._writing: ContextVar[ConnectionKey | None] = ContextVar("connections_writing", default=None)
        backends = [
            connection.capabilities or connection.backend.operations for connection in self._connections.values()
        ]
        every = {field: all(getattr(ops, field) is not None for ops in backends) for field in ("fetch_file", "resolve")}
        every["fetch_files"] = all(ops.fetch_files is not None or ops.fetch_file is not None for ops in backends)
        some = {
            field: any(getattr(ops, field) is not None for ops in backends)
            for field in (
                "fetch_file_link",
                "file_link",
                "fetch_scope",
                "publish",
                "update",
                "deprecate",
                "revoke",
                "delete",
                "delete_revision",
                "list_crafts",
                "search",
                "search_stores",
                "whoami",
                "create_store",
                "update_store",
            )
        }
        self._operations = BackendOperations(
            fetch=self._fetch,
            fetch_content=self._fetch_content,
            fetch_file=self._fetch_file if every["fetch_file"] else None,
            fetch_files=self._fetch_files if every["fetch_files"] else None,
            fetch_file_link=self._fetch_file_link if some["fetch_file_link"] else None,
            file_link=self._file_link if some["file_link"] else None,
            fetch_scope=self._fetch_scope if some["fetch_scope"] else None,
            resolve=self._resolve if every["resolve"] else None,
            list_crafts=self._list_crafts if some["list_crafts"] else None,
            publish=self._publish if some["publish"] else None,
            update=self._update if some["update"] else None,
            deprecate=self._deprecate if some["deprecate"] else None,
            revoke=self._revoke if some["revoke"] else None,
            delete=self._delete if some["delete"] else None,
            delete_revision=self._delete_revision if some["delete_revision"] else None,
            search=self._search if some["search"] else None,
            search_stores=self._search_stores if some["search_stores"] else None,
            whoami=self._whoami if some["whoami"] else None,
            create_store=self._create_store if some["create_store"] else None,
            update_store=self._update_store if some["update_store"] else None,
        )

    def _register(self, name: str, connection: Connection) -> None:
        addressing = connection.backend.addressing
        self._schemes.update(addressing.schemes)
        for prefix in addressing.scope:
            canonical = canonical_scope(prefix)
            self._routes[canonical] = name

    @property
    def operations(self) -> BackendOperations:
        """Return routed operations. Reads absent on any connection stay absent."""
        return self._operations

    @property
    def addressing(self) -> BackendAddressing:
        """Return the combined address policy of the connections."""
        return self

    @property
    def schemes(self) -> frozenset[str]:
        """Return the schemes accepted by any connection."""
        return frozenset(self._schemes)

    @property
    def scope(self) -> frozenset[str | StoreUri]:
        """Return the prefixes and exact stores of every connection."""
        return frozenset(self._routes)

    @property
    def store_identity(self) -> StoreIdentity:
        """Compare normalized addresses literally."""
        return exact_store

    def validate_store(self, store: StoreUri) -> None:
        """Require exactly one connection that accepts the store."""
        self._route(store)

    def retire(self) -> None:
        """Retire the connection serving this context's latest write, if it can be retired.

        Pass this as the client's `invalid_ack`, so an unverifiable write ends only
        the session that produced it.
        """
        name = self._writing.get()
        retire = self._connections[name].retire if name is not None else None
        if retire is not None:
            retire()

    def _addressing(self, name: ConnectionKey) -> BackendAddressing:
        return self._connections[name].backend.addressing

    def _route(self, store: StoreUri) -> ConnectionKey:
        if store.scheme not in self._schemes:
            raise scope_mismatch()
        key = exact_store(store)
        name = next((owner for scope, owner in self._routes.items() if in_scope(key, (scope,))), None)
        if name is None:
            raise InvalidParameterError(
                "store is outside every connection's scope",
                reason=ErrorReason.BACKEND_SCOPE_MISMATCH,
                resource=Resource(kind=ResourceKind.STORE),
            )
        self._addressing(name).validate_store(store)
        return self._store_connections.get(key, name)

    def _reader(self, store: StoreUri) -> BackendOperations:
        name = self._route(store)
        operations = self._connections[name].backend.operations
        active = self._scope.get()
        if active is not None and name not in active[1]:
            stack, entered = active
            if operations.fetch_scope is not None:
                stack.enter_context(operations.fetch_scope())
            entered.add(name)
        return operations

    def _writer(self, store: StoreUri, select: Callable[[BackendOperations], T | None]) -> T:
        self._writing.set(None)
        with confirmed_rejection():
            name = self._route(store)
            operation = select(self._connections[name].backend.operations)
            if operation is None:
                raise ReadOnlyError("the routed connection does not support this write")
        self._writing.set(name)
        return operation

    @contextmanager
    def _fetch_scope(self) -> Iterator[None]:
        if self._scope.get() is not None:
            yield
            return
        with ExitStack() as stack:
            token = self._scope.set((stack, set()))
            try:
                yield
            finally:
                self._scope.reset(token)

    def _fetch(self, uri: CraftUri) -> FetchResult:
        return self._reader(uri.store).fetch(uri)

    def _fetch_content(self, uri: CraftUri) -> FetchContentResult:
        operations = self._reader(uri.store)
        if operations.fetch_content is not None:
            return operations.fetch_content(uri)
        return project_content(uri, operations.fetch(uri), store_identity=exact_store)

    def _fetch_file(self, uri: CraftUri, path: str) -> File:
        return cast("FetchFile", self._reader(uri.store).fetch_file)(uri, path)

    def _fetch_files(self, uri: CraftUri, manifest: Manifest, paths: Sequence[str]) -> Iterator[File]:
        operations = self._reader(uri.store)
        if operations.fetch_files is not None:
            return iter(operations.fetch_files(uri, manifest, paths))
        return (cast("FetchFile", operations.fetch_file)(uri, path) for path in paths)

    def _fetch_file_link(self, uri: CraftUri, path: str, /, *, allow_small: bool = False) -> FileLink | None:
        operation = self._reader(uri.store).fetch_file_link
        return None if operation is None else operation(uri, path, allow_small=allow_small)

    def _file_link(self, uri: CraftUri, file: File, /, *, allow_small: bool = False) -> FileLink | None:
        provider = self._reader(uri.store).file_link
        return None if provider is None else provider(uri, file, allow_small=allow_small)

    def _resolve(self, store: StoreUri) -> ResolveResult:
        name = self._route(store)
        connection = self._connections[name].backend
        result = cast("Resolve", connection.operations.resolve)(store)
        if not in_scope(result.store_uri, connection.addressing.scope):
            raise InvalidDataError("stores/resolve", "canonical URI is outside the selected registration")
        if self._store_connections and self._route(result.store_uri) != name:
            raise InvalidDataError("stores/resolve", "canonical URI selects a different credential context")
        return result

    def _list_crafts(self, request: CraftListRequest) -> CraftListPage:
        operation = self._reader(request.store).list_crafts
        if operation is None:
            raise UnavailableError("connection does not support crafts/list")
        return operation(request)

    def _publish(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        operation = self._writer(uri.store, lambda ops: ops.publish)
        return operation(uri, files, source)

    def _whoami(self, store_uri_prefix: str) -> str | None:
        prefix = normalize_identity_prefix(store_uri_prefix)
        if self._store_connections:
            try:
                store = exact_store(StoreUri(prefix))
            except InvalidDataError:
                pass
            else:
                if store in self._store_connections:
                    operation = self._connections[self._route(store)].backend.operations.whoami
                    return operation(str(store)) if operation is not None else None
        names = {owner for scope, owner in self._routes.items() if identity_prefix_in_scope(prefix, (scope,))}
        if len(names) != 1:
            raise scope_mismatch()
        operation = self._connections[names.pop()].backend.operations.whoami
        return operation(prefix) if operation is not None else None

    def _create_store(self, store: StoreUri, metadata: bytes, store_audience: StoreAudience) -> StoreCreateResult:
        return self._writer(store, lambda ops: ops.create_store)(store, metadata, store_audience)

    def _update_store(self, store: StoreUri, metadata: bytes, expected: str) -> str:
        return self._writer(store, lambda ops: ops.update_store)(store, metadata, expected)

    def _update(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected_index_digest: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        operation = self._writer(uri.store, lambda ops: ops.update)
        return operation(uri, files, expected_index_digest, source)

    def _deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        return self._writer(uri.store, lambda ops: ops.deprecate)(uri, state, expected_index_digest)

    def _revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        return self._writer(uri.store, lambda ops: ops.revoke)(uri, state, expected_index_digest)

    def _delete(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str) -> DeleteResult:
        return self._writer(uri.store, lambda ops: ops.delete)(uri, deletion, expected_index_digest)

    def _delete_revision(
        self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str
    ) -> RevisionDeleteResult:
        return self._writer(uri.store, lambda ops: ops.delete_revision)(uri, deletion, expected_index_digest)

    def _search_plan(self, request: SearchRequest) -> dict[ConnectionKey, SearchRequest]:
        if request.stores is None:
            return dict.fromkeys(self._names, request)
        scopes: dict[ConnectionKey, dict[StoreUri, StoreUri]] = {}
        for store in request.stores:
            scopes.setdefault(self._route(store), {}).setdefault(exact_store(store), store)
        return {name: replace(request, stores=tuple(stores.values())) for name, stores in scopes.items()}

    def _search(self, request: SearchRequest) -> SearchResult:
        results, errors = SearchAccumulator(request.limit, query=request.query, store_identity=self.store_identity), []
        for name, selected in sorted(self._search_plan(request).items(), key=lambda item: str(item[0])):
            try:
                operation = self._connections[name].backend.operations.search
                if operation is None:
                    raise UnavailableError("connection does not support search")
                fragment = operation(selected)
            except OperationError as exc:
                failure = SearchFailure.from_error(exc)
                if selected.stores is None:
                    errors.append(failure.backend_wide())
                else:
                    errors.extend(replace(failure, store=store) for store in selected.stores)
                continue
            validate_search_result(selected, fragment, addressing=self._addressing(name))
            if any(not in_scope(hit.craft.uri.store, self._addressing(name).scope) for hit in fragment.hits):
                raise InvalidDataError(
                    "crafts/search", "candidate is outside the selected registration's address scope"
                )
            results.merge_result(fragment)
            errors.extend(fragment.errors)
        return results.result(tuple(dict.fromkeys(errors)))

    def _search_stores(self, request: StoreSearchRequest) -> tuple[StoreSearchHit, ...]:
        """List candidates from every connection that can list stores.

        A prefix names one address space, so a connection under it that cannot list
        stores fails the request instead of returning fewer candidates. Any other
        connection failure propagates, because the result has no place to report it.
        """
        prefix = request.store_uri_prefix
        stores: dict[StoreUri, StoreSearchHit] = {}
        rejection = scope_mismatch()
        answered = False
        for name in self._names:
            addressing = self._addressing(name)
            if prefix is not None and not accepts_prefix(addressing, prefix):
                continue
            operation = self._connections[name].backend.operations.search_stores
            if operation is None:
                if prefix is not None and any(
                    str(root).startswith(prefix) or (not isinstance(root, StoreUri) and prefix.startswith(root))
                    for root in addressing.scope
                ):
                    raise UnavailableError(f"connection {name} cannot list stores")
                continue
            try:
                candidates = operation(request)
            except OperationError as exc:
                if prefix is None or exc.reason != "backend_scope_mismatch":
                    raise
                rejection = exc
                continue
            answered = True
            validate_store_search(request, candidates, addressing=addressing)
            if any(not in_scope(hit.store_uri, addressing.scope) for hit in candidates):
                raise InvalidDataError(
                    "stores/search", "candidate is outside the selected registration's address scope"
                )
            stores.update((exact_store(hit.store_uri), hit) for hit in candidates)
        if prefix is not None and not answered:
            raise rejection
        return tuple(sorted(stores.values(), key=lambda hit: str(hit.store_uri))[: request.limit])
