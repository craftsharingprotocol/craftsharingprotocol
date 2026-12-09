"""JSON-RPC operation dispatch with transport-independent backend dependencies."""

import json
import logging
import math
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, TypeVar, cast

from pydantic import BaseModel, TypeAdapter, ValidationError

from csp_sdk.backend import (
    Backend,
    DeletionChange,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    ResolveResult,
    StoreSearchQuery,
    StoreSearchRequest,
    validate_list_page,
)
from csp_sdk.backend.addressing import accepts_prefix, identity_prefix_in_scope, in_scope
from csp_sdk.backend.model_errors import stored_data, submitted
from csp_sdk.backend.store import store_metadata_at, store_submission, validate_store_create
from csp_sdk.backend.validation import validate_search_result, validate_store_search
from csp_sdk.errors import (
    CspErrorCode,
    ErrorReason,
    InvalidParameterError,
    InvalidStoredDataError,
    InvalidSubmissionError,
    NotFoundError,
    OperationError,
    Resource,
    ResourceKind,
    UnsupportedSchemeError,
)
from csp_sdk.errors._codes import ERROR_MESSAGES, METHOD_ERRORS
from csp_sdk.model import parse_index
from csp_sdk.model._metadata import omit_optional_null_schemas as _schema
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import CspError, InvalidDataError, PublicationPolicyError
from csp_sdk.model.identity import CraftUri, StoreUri, craft_identity, normalize_uri_scheme
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    VerifiedRevision,
    check_craft_document_serialization,
    verify_revision,
)
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc import _requests as requests
from csp_sdk.rpc import _results as results
from csp_sdk.rpc.errors import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    ContractViolationError,
    encode,
)
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import (
    MAX_BATCH_ITEMS,
    MAX_MESSAGE_BYTES,
    encode_deletion,
    encode_mutation,
    encode_revision_deletion,
    encode_store_create,
    encode_store_search,
    encode_store_update,
    is_binary_format,
)
from csp_sdk.version import CSP_SPEC_VERSION

if TYPE_CHECKING:
    from csp_sdk.backend.operations import (
        CreateStore,
        DeleteCraft,
        DeleteRevision,
        Deprecate,
        ListCrafts,
        Publish,
        Resolve,
        Revoke,
        Search,
        SearchStores,
        Update,
        UpdateStore,
    )

T = TypeVar("T", bound=BaseModel)
METHOD_NOT_FOUND = -32601


class RpcError(Exception):
    """A safe JSON-RPC failure with no backend exception text."""

    def __init__(self, code: int, message: str, *, data: dict | None = None) -> None:
        self.code, self.data = code, data
        super().__init__(message)


def _parse(model: type[T], params: dict) -> T:
    try:
        _reject_nulls(params, model)
        return model.model_validate(params)
    except ValidationError as exc:
        raise RpcError(
            INVALID_PARAMS,
            "Invalid params",
            data=requests.validation_details(exc, model).public(),
        ) from exc
    except (CspError, ValueError) as exc:
        raise RpcError(INVALID_PARAMS, "Invalid params", data=_parameter_data("invalid_value")) from exc


def _parameter_data(reason: str, parameter: str | None = None) -> dict:
    return requests.parameter_details(reason, parameter).public()


def _reject_nulls(
    value: object,
    request_model: type[BaseModel],
    location: tuple[int | str, ...] = (),
) -> None:
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in items:
        path = (*location, key)
        if item is None:
            pointer = requests.parameter_pointer(request_model, path)
            raise RpcError(INVALID_PARAMS, "Invalid params", data=_parameter_data("null_not_allowed", pointer))
        _reject_nulls(item, request_model, path)


def _lifecycle(request: requests.LifecycleMutation) -> LifecycleChange:
    return LifecycleChange(
        request.reason,
        tuple(CraftUri.parse(uri) for uri in request.replaced_by or ()),
    )


@dataclass(frozen=True)
class _Method:
    request: type[BaseModel]
    response: TypeAdapter
    invoke: Callable[[BaseModel], dict]


def _error_message(code: int) -> str:
    return ERROR_MESSAGES[code]


def _withheld(diagnostic: str) -> RpcError:
    """Report a failure the client may not see as a retryable internal error, for reads and mutations alike."""
    return RpcError(INTERNAL_ERROR, "Internal error", data={"diagnostic_id": diagnostic})


def _operation_error(
    error: OperationError,
    method: str,
    request: type[BaseModel],
    *,
    strict: bool,
    fallback_diagnostic_id: str | None = None,
) -> RpcError:
    code, message, data = encode(
        error,
        strict=strict,
        allowed={INVALID_PARAMS, *METHOD_ERRORS[method]},
        fallback_diagnostic_id=fallback_diagnostic_id,
    )
    if code == INTERNAL_ERROR:
        return _withheld(cast("dict", data)["diagnostic_id"])
    if data and "parameter" in data:
        tokens = data.pop("parameter")[1:].split("/")
        location = tuple(int(token) if token.isdecimal() else token for token in tokens)
        if pointer := requests.parameter_pointer(request, location):
            data["parameter"] = pointer
    if error.code is CspErrorCode.PRECONDITION_FAILED:
        if issubclass(request, (requests.Update, requests.ConditionalCraft)):
            data = {**(data or {}), "parameter": "/expected_index_digest"}
        elif issubclass(request, requests.StoreUpdate):
            data = {**(data or {}), "parameter": "/expected_metadata_digest"}
    return RpcError(code, message, data=data)


def _internal_failure(stage: str) -> RpcError:
    diagnostic_id = uuid.uuid4().hex
    logging.getLogger(__name__).error("RPC failure during %s: %s", stage, diagnostic_id)
    return _withheld(diagnostic_id)


class Dispatcher:
    """Expose supported concerns within the locally configured address scope."""

    def __init__(self, backend: Backend, *, strict: bool = False) -> None:
        """Serve one backend; strict dispatch raises when an error breaks the contract."""
        operations = backend.operations
        self.strict = strict
        if operations.resolve is None:
            raise ValueError("RPC retrieval requires resolve for verified canonical store metadata")
        self.operations = operations
        self.addressing = backend.addressing
        self.methods: dict[str, _Method] = {
            Method.DISCOVER: _Method(requests.Empty, results.DISCOVERY, lambda _: self.discover()),
            Method.CRAFT_FETCH: _Method(requests.Fetch, results.FETCH, self._fetch),
            Method.CRAFT_ASSET_FETCH: _Method(requests.FetchAsset, results.FETCH_ASSET, self._fetch_asset),
            Method.STORE_RESOLVE: _Method(requests.Resolve, results.RESOLVE, self._resolve),
        }
        optional = (
            (operations.whoami, Method.WHOAMI, requests.Whoami, results.WHOAMI, self._whoami),
            (operations.list_crafts, Method.CRAFT_LIST, requests.CraftList, results.CRAFT_LIST, self._list_crafts),
            (
                operations.create_store,
                Method.STORE_CREATE,
                requests.StoreCreate,
                results.STORE_CREATE,
                self._create_store,
            ),
            (
                operations.update_store,
                Method.STORE_UPDATE,
                requests.StoreUpdate,
                results.STORE_UPDATE,
                self._update_store,
            ),
            (operations.publish, Method.CRAFT_PUBLISH, requests.Publish, results.PUBLICATION, self._publish),
            (operations.update, Method.CRAFT_UPDATE, requests.Update, results.PUBLICATION, self._update),
            (operations.deprecate, Method.CRAFT_DEPRECATE, requests.Deprecate, results.MUTATION, self._deprecate),
            (operations.deprecate, Method.CRAFT_UNDEPRECATE, requests.Undeprecate, results.MUTATION, self._deprecate),
            (operations.revoke, Method.REVISION_REVOKE, requests.Revoke, results.MUTATION, self._revoke),
            (operations.revoke, Method.REVISION_UNREVOKE, requests.Unrevoke, results.MUTATION, self._revoke),
            (operations.delete, Method.CRAFT_DELETE, requests.Delete, results.DELETION, self._delete),
            (
                operations.delete_revision,
                Method.REVISION_DELETE,
                requests.DeleteRevision,
                results.MUTATION,
                self._delete_revision,
            ),
            (
                operations.search,
                Method.CRAFT_SEARCH,
                requests.Search if operations.content_search else requests.MetadataSearch,
                results.SEARCH,
                self._search,
            ),
            (
                operations.search_stores,
                Method.STORE_SEARCH,
                requests.StoreSearch,
                results.STORE_SEARCH,
                self._search_stores,
            ),
        )
        for operation, method, request, response, invoke in optional:
            if operation is not None:
                self.methods[method] = _Method(request, response, invoke)

    def discover(self) -> dict:
        """Describe the supported binding and exact callable method signatures."""
        methods = []
        schemas = {}
        for name, handler in self.methods.items():
            request = handler.request.model_json_schema(ref_template="#/components/schemas/{model}")
            response = handler.response.json_schema(ref_template="#/components/schemas/{model}")
            for schema in (request, response):
                schemas.update(schema.pop("$defs", {}))
            required = request.get("required", [])
            params = [
                {"name": key, "required": key in required, "schema": schema}
                for key, schema in request["properties"].items()
            ]
            methods.append(
                {
                    "name": name,
                    "paramStructure": "by-name",
                    "params": sorted(params, key=lambda param: not param["required"]),
                    "result": {"name": "result", "schema": response},
                    "errors": [{"code": code, "message": _error_message(code)} for code in METHOD_ERRORS[name]],
                }
            )
        return cast(
            "dict",
            _schema(
                {
                    "openrpc": "1.4.1",
                    "info": {"title": "CSP Backend RPC", "version": CSP_SPEC_VERSION},
                    "x-csp-limits": {
                        "max_message_bytes": MAX_MESSAGE_BYTES,
                        "max_batch_items": MAX_BATCH_ITEMS,
                    },
                    "methods": methods,
                    "components": {"schemas": schemas},
                }
            ),
        )

    def call(self, method: str, params: dict) -> dict:
        """Dispatch one request and expose only stable errors across the boundary."""
        handler = self.methods.get(method)
        if handler is None:
            raise RpcError(METHOD_NOT_FOUND, "Method not found")
        try:
            scope = self.operations.fetch_scope if method in {Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH} else None
            with (scope or nullcontext)():
                result = handler.invoke(_parse(handler.request, params))
                handler.response.validate_python(result, strict=True)
        except OperationError as exc:
            raise _operation_error(exc, method, handler.request, strict=self.strict) from exc
        else:
            return result

    def _store(self, value: str, *, parameter: str = "/store_uri") -> StoreUri:
        try:
            store = StoreUri(value)
        except (CspError, ValueError) as exc:
            raise RpcError(
                INVALID_PARAMS, "Invalid params", data=_parameter_data("invalid_store_uri", parameter)
            ) from exc
        try:
            self.addressing.validate_store(store)
        except (InvalidParameterError, UnsupportedSchemeError) as exc:
            details = exc.details.model_copy(update={"parameter": parameter})
            rejected = OperationError.from_code(CspErrorCode.INVALID_PARAMETER, exc.message, details=details)
            code, message, data = encode(rejected, strict=self.strict)
            raise RpcError(code, message, data=data) from exc
        except (CspError, ValueError) as exc:
            raise RpcError(
                INVALID_PARAMS, "Invalid params", data=_parameter_data("backend_scope_mismatch", parameter)
            ) from exc
        return store

    def _craft(self, value: str) -> CraftUri:
        uri = CraftUri.parse(value)
        self._store(str(uri.store), parameter="/craft_uri")
        return uri

    def _fetch(self, params: BaseModel) -> dict:
        value = cast("requests.Fetch", params)
        uri = self._craft(value.craft)
        with stored_data():
            content = self.operations.fetch_content
            result = content(uri) if content is not None else self.operations.fetch(uri)
            return results.fetch(result, uri, store_identity=self.addressing.store_identity)

    def _fetch_asset(self, params: BaseModel) -> dict:
        value = cast("requests.FetchAsset", params)
        uri = self._craft(value.craft)
        accepts_link = "url" in value.accept
        file_link = self.operations.file_link if accepts_link else None
        fetch_link = self.operations.fetch_file_link if accepts_link and value.path != CRAFT_INDEX_FILENAME else None
        fallback_link = None
        with stored_data():
            if fetch_link is not None:
                accepts_base64 = "base64" in value.accept
                text_possible = "text" in value.accept and not is_binary_format(value.path)
                link = fetch_link(uri, value.path, allow_small=not (accepts_base64 or text_possible))
                if link is not None:
                    return results.fetch_asset_link(link, value.path, uri)
                if text_possible and not accepts_base64:
                    fallback_link = partial(fetch_link, uri, value.path, allow_small=True)
            if self.operations.fetch_file is not None:
                file = self.operations.fetch_file(uri, value.path)
                return results.fetch_asset(file, uri, value, file_link=file_link, fallback_link=fallback_link)
            fetched = self.operations.fetch(uri)
            index = parse_index(fetched.index.raw, uri.store, uri.id, store_identity=self.addressing.store_identity)
            if (
                craft_identity(fetched.uri, self.addressing.store_identity)
                != craft_identity(uri, self.addressing.store_identity)
                or uri.digest not in index.revisions
            ):
                raise InvalidStoredDataError("file revision identity or publication differs")
            revision = verify_revision(fetched.files, cast("str", uri.digest))
            if revision.metadata.id != uri.id:
                raise InvalidStoredDataError("file revision identity differs")
            if value.path == CRAFT_INDEX_FILENAME:
                raise InvalidParameterError(
                    "Craft index is outside the immutable revision",
                    reason=ErrorReason.NOT_IN_REVISION,
                    resource=Resource(kind=ResourceKind.CRAFT_INDEX),
                )
            if value.path not in {file.path for file in revision.files.files}:
                raise NotFoundError(
                    "file is not part of the published revision", resource=Resource(kind=ResourceKind.FILE)
                )
            return results.fetch_asset(
                revision.files.get(value.path),
                uri,
                value,
                file_link=file_link,
                fallback_link=fallback_link,
            )

    def _whoami(self, params: BaseModel) -> dict:
        value = cast("requests.Whoami", params)
        prefix = normalize_uri_scheme(value.store_uri_prefix)
        if not identity_prefix_in_scope(prefix, self.addressing.scope):
            raise RpcError(
                INVALID_PARAMS,
                "Invalid params",
                data=_parameter_data("backend_scope_mismatch", "/store_uri_prefix"),
            )
        operation = cast("Callable[[str], str | None]", self.operations.whoami)
        return {"user_uri": operation(prefix)}

    def _resolve(self, params: BaseModel) -> dict:
        value = cast("requests.Resolve", params)
        with stored_data():
            return results.resolve(self._resolved_store(self._store(value.store)))

    def _resolved_store(self, store: StoreUri) -> ResolveResult:
        result = cast("Resolve", self.operations.resolve)(store)
        if not in_scope(result.store_uri, self.addressing.scope):
            raise InvalidDataError("stores/resolve", "canonical URI is outside the backend scope")
        return result

    def _list_crafts(self, params: BaseModel) -> dict:
        value = cast("requests.CraftList", params)
        self._store(value.store)
        request = value.request()
        operation = cast("ListCrafts", self.operations.list_crafts)
        with stored_data():
            return results.craft_list(validate_list_page(request, operation(request), addressing=self.addressing))

    def _publish(self, params: BaseModel) -> dict:
        value = cast("requests.Publish", params)
        uri, revision, source = self._publication_args(value)
        operation = cast("Publish", self.operations.publish)
        try:
            result = operation(uri, revision.files, source)
        except PublicationPolicyError as exc:
            raise submitted(exc) from exc
        return self._publication_result(result, revision.digest)

    def _create_store(self, params: BaseModel) -> dict:
        value = cast("requests.StoreCreate", params)
        store = self._store(value.store)
        metadata = dump(
            {
                "csp_spec": CSP_SPEC_VERSION,
                "uri": str(store),
                **value.metadata.model_dump(by_alias=True, exclude_unset=True),
            }
        )
        store_submission(store, metadata, store_identity=self.addressing.store_identity)
        result = cast("CreateStore", self.operations.create_store)(store, metadata, value.audience)
        try:
            validate_store_create(
                result, store, metadata, value.audience, store_identity=self.addressing.store_identity
            )
        except Exception as exc:
            raise RuntimeError("store creation acknowledgement failed validation") from exc
        return encode_store_create(result)

    def _update_store(self, params: BaseModel) -> dict:
        value = cast("requests.StoreUpdate", params)
        store = self._store(value.store)
        metadata = dump(
            {
                "csp_spec": CSP_SPEC_VERSION,
                "uri": str(store),
                **value.metadata.model_dump(by_alias=True, exclude_unset=True),
            }
        )
        store_submission(store, metadata, store_identity=self.addressing.store_identity)
        result = cast("UpdateStore", self.operations.update_store)(store, metadata, value.expected)
        if result != store_metadata_digest(metadata):
            try:
                canonical = self._resolved_store(store).store_uri
                if result != store_metadata_digest(store_metadata_at(metadata, canonical)):
                    raise InvalidDataError("stores/update", "digest differs from the submitted replacement")
            except Exception as exc:
                raise RuntimeError("store update acknowledgement failed validation") from exc
        return encode_store_update(result)

    def _update(self, params: BaseModel) -> dict:
        value = cast("requests.Update", params)
        uri, revision, source = self._publication_args(value)
        operation = cast("Update", self.operations.update)
        files = revision.files
        try:
            result = operation(uri, files, value.expected_index_digest, source)
        except PublicationPolicyError as exc:
            raise submitted(exc) from exc
        return self._publication_result(result, revision.digest)

    def _publication_result(self, result: MutationResult, expected: str) -> dict:
        if result.revision != expected or result.index.default_revision_digest != expected:
            raise RuntimeError("publication acknowledgement differs from the generated revision")
        return encode_mutation(result, store_identity=self.addressing.store_identity, publication=True)

    def _deprecate(self, params: BaseModel) -> dict:
        value = cast("requests.Deprecate | requests.Undeprecate", params)
        operation = cast("Deprecate", self.operations.deprecate)
        state = _lifecycle(value) if isinstance(value, requests.Deprecate) else LifecycleClear(value.reason)
        return encode_mutation(
            operation(self._craft(value.craft), state, value.expected_index_digest),
            store_identity=self.addressing.store_identity,
        )

    def _revoke(self, params: BaseModel) -> dict:
        value = cast("requests.Revoke | requests.Unrevoke", params)
        operation = cast("Revoke", self.operations.revoke)
        state = _lifecycle(value) if isinstance(value, requests.Revoke) else LifecycleClear(value.reason)
        return encode_mutation(
            operation(self._craft(value.craft), state, value.expected_index_digest),
            store_identity=self.addressing.store_identity,
        )

    def _delete(self, params: BaseModel) -> dict:
        value = cast("requests.Delete", params)
        operation = cast("DeleteCraft", self.operations.delete)
        deletion = DeletionChange(value.reason)
        return encode_deletion(operation(self._craft(value.craft), deletion, value.expected_index_digest))

    def _delete_revision(self, params: BaseModel) -> dict:
        value = cast("requests.DeleteRevision", params)
        operation = cast("DeleteRevision", self.operations.delete_revision)
        deletion = DeletionChange(value.reason)
        return encode_revision_deletion(
            operation(self._craft(value.craft), deletion, value.expected_index_digest),
            store_identity=self.addressing.store_identity,
        )

    def _search(self, params: BaseModel) -> dict:
        value = cast("requests.Search", params)
        try:
            request = value.request()
        except (CspError, ValueError) as exc:
            raise RpcError(INVALID_PARAMS, "Invalid params", data=_parameter_data("invalid_value")) from exc
        for index, store in enumerate(request.stores or ()):
            self._store(str(store), parameter=f"/store_uris/{index}")
        with stored_data():
            result = cast("Search", self.operations.search)(request)
            return results.search(
                validate_search_result(request, result, addressing=self.addressing), strict=self.strict
            )

    def _search_stores(self, params: BaseModel) -> dict:
        value = cast("requests.StoreSearch", params)
        request = StoreSearchRequest(
            value.limit, value.store_uri_prefix, StoreSearchQuery(value.query.text) if value.query is not None else None
        )
        if request.store_uri_prefix is not None and not accepts_prefix(self.addressing, request.store_uri_prefix):
            raise RpcError(
                INVALID_PARAMS, "Invalid params", data=_parameter_data("backend_scope_mismatch", "/store_uri_prefix")
            )
        return encode_store_search(
            validate_store_search(
                request, cast("SearchStores", self.operations.search_stores)(request), addressing=self.addressing
            )
        )

    def _publication_args(self, value: requests.Publish) -> tuple[CraftUri, VerifiedRevision, CraftUri | None]:
        uri = self._craft(value.craft)
        source = CraftUri.parse(value.source_craft_uri) if value.source_craft_uri else None
        same_store = source is not None and self.addressing.store_identity(
            source.store
        ) == self.addressing.store_identity(uri.store)
        if same_store:
            raise RpcError(
                INVALID_PARAMS, "Invalid params", data=_parameter_data("source_store_mismatch", "/source_craft_uri")
            )
        try:
            revision = value.revision.build()
            check_craft_document_serialization(revision)
            if revision.metadata.id != uri.id:
                raise InvalidDataError(f"{CRAFT_DOCUMENT_FILENAME}:id", "input identity differs from destination")
            if value.expected_revision_digest is not None and revision.digest != value.expected_revision_digest:
                raise InvalidDataError(
                    CRAFT_MANIFEST_FILENAME,
                    "generated manifest differs from the expected revision",
                    code=ErrorReason.MANIFEST_DIGEST_MISMATCH,
                    resource=Resource(kind=ResourceKind.CRAFT_MANIFEST),
                )
        except (CspError, ValueError) as exc:
            error = (
                submitted(exc)
                if isinstance(exc, CspError)
                else InvalidSubmissionError("invalid-submission", reason=ErrorReason.INVALID_DATA)
            )
            code, message, data = encode(error, strict=self.strict)
            raise RpcError(code, message, data=data) from exc
        return uri, revision, source


def error_response(identity: str | float | None, code: int, message: str, data: dict | None = None) -> dict:
    """Build a JSON-RPC error without backend diagnostic details."""
    error: dict = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": identity, "error": error}


def _envelope(document: dict) -> None:
    if (
        document.get("jsonrpc") != "2.0"
        or not isinstance(document.get("method"), str)
        or type(document.get("id")) not in (str, int, float, type(None))
        or (isinstance(document.get("id"), float) and not math.isfinite(document["id"]))
        or ("params" in document and not isinstance(document["params"], (dict, list)))
    ):
        raise RpcError(-32600, "Invalid Request")


def _request(
    dispatcher: Dispatcher,
    document: object,
    *,
    failure: OperationError | RpcError | None = None,
    fallback_diagnostic_id: str | None = None,
) -> dict | None:
    if not isinstance(document, dict):
        return error_response(None, -32600, "Invalid Request")
    try:
        _envelope(document)
    except RpcError as exc:
        return error_response(None, exc.code, str(exc))
    identity = document.get("id")
    try:
        params = document.get("params", {})
        if not isinstance(params, dict):
            raise RpcError(INVALID_PARAMS, "Invalid params", data=_parameter_data("named_parameters_required"))
        if isinstance(failure, OperationError):
            handler = dispatcher.methods.get(document["method"])
            request = handler.request if handler else requests.Empty
            raise _operation_error(
                failure,
                document["method"],
                request,
                strict=dispatcher.strict,
                fallback_diagnostic_id=fallback_diagnostic_id,
            )
        if failure is not None:
            raise failure
        result = dispatcher.call(document["method"], params)
        response = {"jsonrpc": "2.0", "id": identity, "result": result}
        json.dumps(response, allow_nan=False)
    except RpcError as exc:
        response = error_response(identity, exc.code, str(exc), exc.data)
    except ContractViolationError:
        raise
    except Exception:  # noqa: BLE001
        withheld = _internal_failure("request dispatch")
        response = error_response(identity, withheld.code, str(withheld), withheld.data)
    return response if "id" in document else None


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON member")
    return result


def _number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def _batch(dispatcher: Dispatcher, documents: list) -> list[dict] | None:
    fetches = all(
        isinstance(item, dict) and item.get("method") in (Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH)
        for item in documents
    )
    scope = dispatcher.operations.fetch_scope if fetches else None
    responses: list[dict | None] = [None] * len(documents)
    failure: OperationError | RpcError | None = None
    fallback_diagnostic_id = None
    try:
        with (scope or nullcontext)():
            responses = [_request(dispatcher, item) for item in documents]
    except OperationError as exc:
        failure = exc
        fallback_diagnostic_id = uuid.uuid4().hex
    except ContractViolationError:
        raise
    except Exception:  # noqa: BLE001
        failure = _internal_failure("batch scope")
    if failure is not None:
        responses = [
            response
            if response is not None and response.get("error", {}).get("code") in (-32600, INVALID_PARAMS)
            else _request(dispatcher, item, failure=failure, fallback_diagnostic_id=fallback_diagnostic_id)
            for item, response in zip(documents, responses, strict=True)
        ]
    return [response for response in responses if response is not None] or None


def dispatch_line(dispatcher: Dispatcher, raw: bytes) -> dict | list[dict] | None:
    """Handle one bounded frame, including batches and silent notifications."""
    if len(raw) > MAX_MESSAGE_BYTES or raw.startswith(b"\xef\xbb\xbf"):
        return error_response(None, -32700, "Parse error")
    try:
        document = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_float=_number, parse_constant=_number
        )
    except (ValueError, RecursionError):
        return error_response(None, -32700, "Parse error")
    if isinstance(document, list):
        if not 1 <= len(document) <= MAX_BATCH_ITEMS:
            return error_response(None, -32600, "Invalid Request")
        return _batch(dispatcher, document)
    return _request(dispatcher, document)
