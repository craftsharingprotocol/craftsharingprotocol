"""Parameter failures expose stable reasons without echoing submitted values."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import OTHER_ID, RPC_URI, BackendStub, RpcRetrieval
from pydantic import field_validator
from pydantic_core import PydanticCustomError
from test_server import _call

from csp_sdk.backend import BackendOperations, SearchRequest, UriPrefixAddressing
from csp_sdk.backend.contracts import MAX_URI_ITEMS
from csp_sdk.errors import ErrorDetails, OperationError, PreconditionFailedError, Resource
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc import _requests as requests
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import encode_publication

PRIVATE_VALUE = "private-user-value-6f0b"
INVALID_PARAMS = -32602
PRECONDITION_FAILED = 1007


@pytest.fixture
def backend() -> tuple[Dispatcher, Mock]:
    """Expose all concerns while recording premature backend invocation."""
    operations = Mock()
    backend = BackendOperations(
        fetch=operations.fetch,
        fetch_file=operations.fetch_file,
        resolve=operations.resolve,
        publish=operations.publish,
        update=operations.update,
        create_store=operations.create_store,
        update_store=operations.update_store,
        deprecate=operations.deprecate,
        revoke=operations.revoke,
        delete=operations.delete,
        delete_revision=operations.delete_revision,
        search=operations.search,
        search_stores=operations.search_stores,
    )
    return Dispatcher(BackendStub(operations=backend, addressing=UriPrefixAddressing("csp+demo://"))), operations


def valid_params(method: str) -> dict:
    """Build valid request shapes independently from the validation under test."""
    fetched = RpcRetrieval().fetch(RPC_URI)
    pinned = str(replace(RPC_URI, digest=fetched.index.default_revision_digest))
    if method in (Method.STORE_RESOLVE, Method.CRAFT_SEARCH):
        return {"store_uri": str(RPC_URI.store)} if method == Method.STORE_RESOLVE else {}
    if method in (Method.STORE_CREATE, Method.STORE_UPDATE):
        scope = (
            {"audience": {"scope": "personal"}}
            if method == Method.STORE_CREATE
            else {"expected_metadata_digest": "sha256:" + "a" * 64}
        )
        return {
            "store_uri": str(RPC_URI.store),
            "metadata": {
                "name": "example-store",
                "description": "Example",
                "guidelines": "Review before publishing",
                "tags": [],
                "curator": {"uri": "github.com/alice"},
            },
            **scope,
        }
    if method == Method.CRAFT_ASSET_FETCH:
        return {"craft_uri": pinned, "path": "references/example.md"}
    if method == Method.CRAFT_FETCH:
        return {"craft_uri": str(RPC_URI)}
    if method in (Method.CRAFT_PUBLISH, Method.CRAFT_UPDATE):
        params = {"craft_uri": str(RPC_URI), **encode_publication(fetched.files)}
        if method == Method.CRAFT_UPDATE:
            params["expected_index_digest"] = fetched.index.digest
        return params
    return {
        "craft_uri": pinned
        if method in (Method.REVISION_REVOKE, Method.REVISION_UNREVOKE, Method.REVISION_DELETE)
        else str(RPC_URI),
        "reason": "Review required",
        "expected_index_digest": fetched.index.digest,
    }


def parameter_response(dispatcher: Dispatcher, method: str, params: dict) -> dict:
    """Require the existing error envelope and exclude user data from public details."""
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    response = dispatch_line(dispatcher, raw)
    assert isinstance(response, dict)
    error = response["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["message"] == "Invalid params"
    data = error["data"]
    assert set(data) <= {"reason", "resource", "parameter", "diagnostic_id"}
    assert isinstance(data["reason"], str)
    assert data["reason"]
    assert PRIVATE_VALUE not in json.dumps(response)
    return data


def test_store_list_limit_precedes_backend_access(backend: tuple[Dispatcher, Mock]) -> None:
    """Reject an oversized explicit search scope before any per-store access."""
    dispatcher, operations = backend
    params = {"store_uris": [f"csp+demo://team/store-{index}" for index in range(MAX_URI_ITEMS + 1)]}
    data = parameter_response(dispatcher, Method.CRAFT_SEARCH, params)
    assert data["reason"] == "out_of_range"
    assert data["parameter"] == "/store_uris"
    assert operations.mock_calls == []


def test_native_search_scope_has_the_same_uri_limit() -> None:
    """Embedded consumers cannot bypass the wire scope bound."""
    stores = tuple(StoreUri(f"csp+demo://team/store-{index}") for index in range(MAX_URI_ITEMS + 1))
    assert len(SearchRequest(stores=stores[:MAX_URI_ITEMS]).stores) == MAX_URI_ITEMS
    with pytest.raises(OperationError):
        SearchRequest(stores=stores)


def test_file_request_requires_returned_craft_revision(backend: tuple[Dispatcher, Mock]) -> None:
    """An unpinned file request identifies the missing revision before retrieval."""
    dispatcher, operations = backend
    data = parameter_response(
        dispatcher, Method.CRAFT_ASSET_FETCH, {"craft_uri": str(RPC_URI), "path": "references/example.md"}
    )
    assert data == {
        "reason": "craft_uri_revision_required",
        "resource": {"kind": "revision"},
        "parameter": "/craft_uri",
    }
    assert operations.mock_calls == []


def test_store_search_prefix_reports_backend_scope(backend: tuple[Dispatcher, Mock]) -> None:
    """A different scheme identifies routing failure without accessing a store."""
    dispatcher, operations = backend
    data = parameter_response(dispatcher, Method.STORE_SEARCH, {"store_uri_prefix": "csp+other://team/"})
    assert data == {
        "reason": "backend_scope_mismatch",
        "resource": {"kind": "store"},
        "parameter": "/store_uri_prefix",
    }
    assert operations.mock_calls == []


@pytest.mark.parametrize("method", [Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH, Method.CRAFT_PUBLISH])
def test_missing_craft_uri_is_rejected(backend: tuple[Dispatcher, Mock], method: str) -> None:
    """Required request fields are checked without entering backend code."""
    dispatcher, operations = backend
    params = valid_params(method)
    del params["craft_uri"]
    assert parameter_response(dispatcher, method, params)["reason"] == "required"
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (None, "null_not_allowed"),
        (42, "expected_string"),
        ([], "expected_string"),
        ({"secret": PRIVATE_VALUE}, "expected_string"),
    ],
)
def test_craft_uri_type_is_actionable(backend: tuple[Dispatcher, Mock], value: object, reason: str) -> None:
    """Wrong JSON types cannot leak their values through parser diagnostics."""
    dispatcher, operations = backend
    assert parameter_response(dispatcher, Method.CRAFT_FETCH, {"craft_uri": value})["reason"] == reason
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("gh:alice", "invalid_user_uri"),
        ("github.com/alice/extra", "invalid_user_uri"),
        ("github.com/alice\n", "invalid_user_uri"),
        (42, "expected_string"),
        ({"secret": PRIVATE_VALUE}, "expected_string"),
    ],
)
def test_identity_parameter_reasons(backend: tuple[Dispatcher, Mock], value: object, reason: str) -> None:
    """Identity syntax and JSON type failures retain distinct protocol reasons."""
    dispatcher, operations = backend
    data = parameter_response(dispatcher, Method.CRAFT_SEARCH, {"filters": {"author": value}})
    assert data["reason"] == reason
    assert data["parameter"] == "/filters/author"
    assert operations.mock_calls == []


@pytest.mark.parametrize("method", [Method.CRAFT_DEPRECATE, Method.REVISION_REVOKE])
@pytest.mark.parametrize(
    ("replaced_by", "reason"),
    [
        (str(RPC_URI), "expected_array"),
        ([], "out_of_range"),
        ([PRIVATE_VALUE], "invalid_craft_uri"),
        ([str(RPC_URI), str(RPC_URI)], "invalid_value"),
    ],
)
def test_replacement_list_reasons(
    backend: tuple[Dispatcher, Mock], method: str, replaced_by: object, reason: str
) -> None:
    """Successor lists reject scalars, empty lists, bad addresses, and repeats without echoing them."""
    dispatcher, operations = backend
    params = valid_params(method)
    params["replaced_by"] = replaced_by
    data = parameter_response(dispatcher, method, params)
    assert data["reason"] == reason
    assert data["parameter"] == ("/replaced_by/0" if reason == "invalid_craft_uri" else "/replaced_by")
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("set_method", "clear_method", "former_field"),
    [
        (Method.CRAFT_DEPRECATE, Method.CRAFT_UNDEPRECATE, "deprecation"),
        (Method.REVISION_REVOKE, Method.REVISION_UNREVOKE, "revocation"),
    ],
)
def test_lifecycle_set_and_clear_have_distinct_parameters(
    backend: tuple[Dispatcher, Mock], set_method: str, clear_method: str, former_field: str
) -> None:
    """Reject invalid set and clear parameters before invoking the backend."""
    dispatcher, operations = backend
    valid = valid_params(set_method)
    base = {key: valid[key] for key in ("craft_uri", "expected_index_digest")}
    for method in (set_method, clear_method):
        assert parameter_response(dispatcher, method, base)["reason"] == "required"
        assert parameter_response(dispatcher, method, {**valid, "reason": ""})["parameter"] == "/reason"
        assert (
            parameter_response(dispatcher, method, {**valid, "by": "github.com/alice"})["reason"] == "unknown_parameter"
        )
    for field, value in [
        ("replaced_by", [str(RPC_URI)]),
        ("clear", True),
        (former_field, {"reason": valid["reason"]}),
    ]:
        assert parameter_response(dispatcher, clear_method, {**valid, field: value})["reason"] == "unknown_parameter"
    for field, value in [("clear", True), (former_field, {"reason": valid["reason"]})]:
        assert parameter_response(dispatcher, set_method, {**valid, field: value})["reason"] == "unknown_parameter"
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (0, "out_of_range"),
        (-1, "out_of_range"),
        (1001, "out_of_range"),
        (True, "expected_integer"),
        ("100", "expected_integer"),
    ],
)
def test_search_limit_validation(backend: tuple[Dispatcher, Mock], value: object, reason: str) -> None:
    """Result limits preserve the distinction between bound and type failures."""
    dispatcher, operations = backend
    assert parameter_response(dispatcher, Method.CRAFT_SEARCH, {"limit": value})["reason"] == reason
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("method", "changes", "reason"),
    [
        (Method.CRAFT_PUBLISH, {"source_craft_uri": None}, "null_not_allowed"),
        (Method.CRAFT_SEARCH, {"filters": {"author": None}}, "null_not_allowed"),
        (Method.CRAFT_SEARCH, {"store_uris": None}, "null_not_allowed"),
        (Method.CRAFT_UPDATE, {"expected_index_digest": "sha256:abcd"}, "invalid_digest"),
    ],
)
def test_optional_nulls_and_full_digest_rules(
    backend: tuple[Dispatcher, Mock], method: str, changes: dict, reason: str
) -> None:
    """Optional omission and full digest requirements use stable rejection reasons."""
    dispatcher, operations = backend
    assert parameter_response(dispatcher, method, {**valid_params(method), **changes})["reason"] == reason
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("method", "params", "reason"),
    [
        (Method.CRAFT_FETCH, {"craft_uri": PRIVATE_VALUE}, "invalid_craft_uri"),
        (Method.CRAFT_FETCH, {"craft_uri": str(RPC_URI) + "@sha256:abcd"}, "invalid_craft_uri"),
        (Method.STORE_RESOLVE, {"store_uri": PRIVATE_VALUE}, "invalid_store_uri"),
        (Method.CRAFT_SEARCH, {"store_uris": [PRIVATE_VALUE]}, "invalid_store_uri"),
        (Method.CRAFT_SEARCH, {"query": None}, "null_not_allowed"),
        (Method.CRAFT_SEARCH, {"query": {"text": PRIVATE_VALUE, "match": "semantic"}}, "invalid_choice"),
        (Method.CRAFT_SEARCH, {"query": {"text": PRIVATE_VALUE + "\nsecond line"}}, "invalid_query"),
        (Method.CRAFT_SEARCH, {"query": {"text": PRIVATE_VALUE, "case_sensitive": "false"}}, "expected_boolean"),
    ],
)
def test_address_and_query_rejections(backend: tuple[Dispatcher, Mock], method: str, params: dict, reason: str) -> None:
    """Nested syntax and cross-field failures never expose submitted values."""
    dispatcher, operations = backend
    data = parameter_response(dispatcher, method, params)
    assert data["reason"] == reason
    if reason == "invalid_store_uri":
        assert data["resource"]["kind"] == "store"
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    "path", ["../" + PRIVATE_VALUE, "references/../" + PRIVATE_VALUE, "/" + PRIVATE_VALUE, "content\\" + PRIVATE_VALUE]
)
def test_unsafe_file_paths_are_not_echoed(backend: tuple[Dispatcher, Mock], path: str) -> None:
    """Unsafe paths receive one stable reason even when they contain a secret."""
    dispatcher, operations = backend
    params = {**valid_params(Method.CRAFT_ASSET_FETCH), "path": path}
    assert parameter_response(dispatcher, Method.CRAFT_ASSET_FETCH, params)["reason"] == "invalid_path"
    assert operations.mock_calls == []


def test_unknown_parameter_names_and_values_are_not_echoed(backend: tuple[Dispatcher, Mock]) -> None:
    """Many unknown fields cannot expand the public error or reveal their names."""
    dispatcher, operations = backend
    params = {"craft_uri": str(RPC_URI), **{PRIVATE_VALUE + str(index): PRIVATE_VALUE for index in range(100)}}
    assert parameter_response(dispatcher, Method.CRAFT_FETCH, params) == {"reason": "unknown_parameter"}
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("method", "params", "reason", "parameter"),
    [
        (Method.STORE_RESOLVE, {"store_uri": None}, "null_not_allowed", "/store_uri"),
        (Method.CRAFT_SEARCH, {"query": {"text": None}}, "null_not_allowed", "/query/text"),
        (Method.CRAFT_SEARCH, {"query": {"text": " "}}, "invalid_query", "/query/text"),
        (Method.CRAFT_SEARCH, {"query": {"text": "retry", "match": "semantic"}}, "invalid_choice", "/query/match"),
        (Method.STORE_RESOLVE, {"store_uri": str(RPC_URI.store), "limit": 2}, "unknown_parameter", None),
        (Method.STORE_RESOLVE, {"store_uri": "csp+other://team/store"}, "backend_scope_mismatch", "/store_uri"),
        (
            Method.CRAFT_FETCH,
            {"craft_uri": f"csp+other://team/store#{RPC_URI.id}"},
            "backend_scope_mismatch",
            "/craft_uri",
        ),
        (Method.STORE_SEARCH, {"store_uri_prefix": "csp+demo://team/?q=x"}, "invalid_store_uri", "/store_uri_prefix"),
        (Method.STORE_SEARCH, {"query": {"text": "first\nsecond"}}, "invalid_query", "/query/text"),
        (Method.STORE_SEARCH, {"query": {}}, "required", "/query/text"),
    ],
)
def test_rejection_identifies_only_parameters_declared_by_the_method(
    backend: tuple[Dispatcher, Mock], method: Method, params: dict, reason: str, parameter: str | None
) -> None:
    """Report the declared parameter without echoing request data or unrelated names."""
    dispatcher, operations = backend
    data = parameter_response(dispatcher, method, params)
    assert data["reason"] == reason
    assert data.get("parameter") == parameter
    assert operations.mock_calls == []


def test_format_filter_is_rejected_before_backend_access(backend: tuple[Dispatcher, Mock]) -> None:
    """Unknown filters cannot silently broaden a search."""
    dispatcher, roles = backend
    params = {"filters": {"format": "markdown"}}
    expected = {"reason": "unknown_parameter", "parameter": "/filters"}
    assert parameter_response(dispatcher, Method.CRAFT_SEARCH, params) == expected
    assert roles.mock_calls == []


@pytest.mark.parametrize("method", [Method.STORE_CREATE, Method.STORE_UPDATE])
@pytest.mark.parametrize(
    ("curator", "reason"),
    [({"uri": "invalid"}, "invalid_user_uri"), ({"uri": None}, "null_not_allowed"), ({}, "required")],
)
def test_store_curator_uri_pointer(
    backend: tuple[Dispatcher, Mock], method: Method, curator: dict, reason: str
) -> None:
    """Locate the curator URI for malformed, null, and missing values."""
    dispatcher, operations = backend
    params = valid_params(method)
    params["metadata"]["curator"] = curator
    data = parameter_response(dispatcher, method, params)
    assert data == {"reason": reason, "parameter": "/metadata/curator/uri"}
    assert ErrorDetails.decode(data).parameter == "/metadata/curator/uri"
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("method", "changes", "reason", "pointer"),
    [
        (Method.STORE_CREATE, {"audience": {"scope": "invalid"}}, "invalid_choice", "/audience/scope"),
        (Method.CRAFT_ASSET_FETCH, {"accept": ["text", "invalid"]}, "invalid_choice", "/accept/1"),
        (Method.CRAFT_SEARCH, {"filters": {PRIVATE_VALUE: None}}, "null_not_allowed", "/filters"),
    ],
)
def test_nested_locations_share_the_request_shape(
    backend: tuple[Dispatcher, Mock], method: Method, changes: dict, reason: str, pointer: str
) -> None:
    """Resolve field and array positions without echoing arbitrary keys."""
    dispatcher, operations = backend
    assert parameter_response(dispatcher, method, valid_params(method) | changes) == {
        "reason": reason,
        "parameter": pointer,
    }
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("method", "operation", "parameter"),
    [
        (Method.CRAFT_UPDATE, "update", "/expected_index_digest"),
        (Method.CRAFT_DEPRECATE, "deprecate", "/expected_index_digest"),
        (Method.CRAFT_UNDEPRECATE, "deprecate", "/expected_index_digest"),
        (Method.REVISION_REVOKE, "revoke", "/expected_index_digest"),
        (Method.REVISION_UNREVOKE, "revoke", "/expected_index_digest"),
        (Method.CRAFT_DELETE, "delete", "/expected_index_digest"),
        (Method.REVISION_DELETE, "delete_revision", "/expected_index_digest"),
        (Method.STORE_UPDATE, "update_store", "/expected_metadata_digest"),
    ],
)
def test_stale_write_points_to_its_precondition(
    backend: tuple[Dispatcher, Mock], method: Method, operation: str, parameter: str
) -> None:
    """Locate the digest a caller must refresh when reviewed state changes."""
    dispatcher, operations = backend
    getattr(operations, operation).side_effect = PreconditionFailedError("reviewed state changed")
    error = _call(dispatcher, method, valid_params(method))["error"]
    assert error["code"] == PRECONDITION_FAILED
    assert error["data"]["parameter"] == parameter


@pytest.mark.parametrize(
    ("method", "pinned"),
    [
        (Method.CRAFT_PUBLISH, True),
        (Method.CRAFT_UPDATE, True),
        (Method.CRAFT_DEPRECATE, True),
        (Method.REVISION_REVOKE, False),
    ],
)
def test_mutation_revision_selection_rules(backend: tuple[Dispatcher, Mock], method: str, *, pinned: bool) -> None:
    """Mutation pin rules are checked before writes begin."""
    dispatcher, operations = backend
    params = valid_params(method)
    selected = RpcRetrieval().fetch(RPC_URI).index.default_revision_digest if pinned else None
    params["craft_uri"] = str(replace(RPC_URI, digest=selected))
    data = parameter_response(dispatcher, method, params)
    assert data["reason"] == ("revision_not_allowed" if pinned else "craft_uri_revision_required")
    assert data["resource"]["kind"] == "revision"
    assert operations.mock_calls == []


@pytest.mark.parametrize("fault", ["unpinned", "other-id", "same-store"])
def test_publication_source_constraints(backend: tuple[Dispatcher, Mock], fault: str) -> None:
    """Sources select the same Craft identity in another store at an exact revision."""
    dispatcher, operations = backend
    source = CraftUri(
        StoreUri("csp+demo://other/store"),
        RPC_URI.id,
        RpcRetrieval().fetch(RPC_URI).index.default_revision_digest,
    )
    source = {
        "unpinned": replace(source, digest=None),
        "other-id": replace(source, id=OTHER_ID),
        "same-store": replace(source, store=RPC_URI.store),
    }[fault]
    params = {**valid_params(Method.CRAFT_PUBLISH), "source_craft_uri": str(source)}
    expected = {
        "unpinned": "source_revision_required",
        "other-id": "source_identity_mismatch",
        "same-store": "source_store_mismatch",
    }[fault]
    data = parameter_response(dispatcher, Method.CRAFT_PUBLISH, params)
    assert data["reason"] == expected
    assert operations.mock_calls == []


@pytest.mark.parametrize("method", [Method.CRAFT_PUBLISH, Method.CRAFT_UPDATE])
@pytest.mark.parametrize("document", [{"text": "Craft document"}, {"base64": "YQ=="}])
def test_publication_document_requires_a_string(
    backend: tuple[Dispatcher, Mock], method: str, document: dict[str, str]
) -> None:
    """Reject encoding wrappers before a publication can reach the backend."""
    dispatcher, operations = backend
    params = valid_params(method)
    params["revision"]["document"] = document
    assert parameter_response(dispatcher, method, params) == {
        "reason": "expected_string",
        "parameter": "/revision/document",
    }
    assert operations.mock_calls == []


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("text-type", "expected_string"),
        ("surrogate", "invalid_text_encoding"),
        ("base64", "invalid_base64"),
        ("base64-type", "expected_string"),
        ("noncanonical-base64", "invalid_base64"),
        ("null-text", "null_not_allowed"),
        ("null-base64", "null_not_allowed"),
        ("null-file", "null_not_allowed"),
        ("both", "content_encoding_required"),
        ("neither", "content_encoding_required"),
        ("duplicate", "invalid_file_paths"),
        ("traversal", "invalid_path"),
    ],
)
def test_upload_encoding_and_membership_errors(backend: tuple[Dispatcher, Mock], fault: str, reason: str) -> None:
    """Upload syntax and encoding fail before parsing or publishing revision bytes."""
    dispatcher, operations = backend
    params = valid_params(Method.CRAFT_PUBLISH)
    encodings = {
        "text-type": {"text": {"secret": PRIVATE_VALUE}},
        "surrogate": {"text": "\ud800"},
        "base64": {"base64": PRIVATE_VALUE},
        "base64-type": {"base64": 42},
        "noncanonical-base64": {"base64": "YR=="},
        "null-text": {"text": None},
        "null-base64": {"base64": None},
        "both": {"text": "body", "base64": "Ym9keQ=="},
        "neither": {},
    }
    path = ("../" if fault == "traversal" else "references/") + PRIVATE_VALUE
    asset = encodings.get(fault, {"text": "body"})
    params["revision"]["assets"] = {path: None if fault == "null-file" else asset}
    if fault == "duplicate":
        params["revision"]["assets"][path.upper()] = asset
    assert parameter_response(dispatcher, Method.CRAFT_PUBLISH, params) == {
        "reason": reason,
        "parameter": "/revision/assets",
    }
    assert operations.mock_calls == []


@pytest.mark.parametrize("extra", [{"sha256": PRIVATE_VALUE}, {PRIVATE_VALUE: PRIVATE_VALUE}])
def test_base64_extra_fields_do_not_report_missing_text(backend: tuple[Dispatcher, Mock], extra: dict) -> None:
    """The unused text variant cannot hide forbidden fields in a Base64 upload."""
    dispatcher, operations = backend
    params = valid_params(Method.CRAFT_PUBLISH)
    params["revision"]["assets"] = {"references/" + PRIVATE_VALUE: {"base64": "YQ==", **extra}}
    assert parameter_response(dispatcher, Method.CRAFT_PUBLISH, params) == {
        "reason": "unknown_parameter",
        "parameter": "/revision/assets",
    }
    assert operations.mock_calls == []


@pytest.mark.parametrize("numeric", [False, True])
def test_custom_validator_diagnostics_are_not_exposed(backend: tuple[Dispatcher, Mock], *, numeric: bool) -> None:
    """Validator text and numeric context cannot become public parameter diagnostics."""
    private_number = 73489210

    class HostileFetch(requests.Fetch):
        @field_validator("craft")
        @classmethod
        def private_validation(cls, _value: str) -> str:
            if numeric:
                raise PydanticCustomError("greater_than_equal", PRIVATE_VALUE, {"ge": private_number})
            raise ValueError(PRIVATE_VALUE)

    dispatcher, operations = backend
    dispatcher.methods[Method.CRAFT_FETCH] = replace(dispatcher.methods[Method.CRAFT_FETCH], request=HostileFetch)
    data = parameter_response(dispatcher, Method.CRAFT_FETCH, {"craft_uri": str(RPC_URI)})
    assert data["reason"] == ("out_of_range" if numeric else "invalid_value")
    assert str(private_number) not in json.dumps(data)
    assert operations.mock_calls == []


@pytest.mark.parametrize("details", [None, ErrorDetails(reason="invalid_path", resource=Resource(kind="revision"))])
def test_backend_parameter_diagnostics_are_not_exposed(
    backend: tuple[Dispatcher, Mock], details: ErrorDetails | None
) -> None:
    """Backend messages stay private while existing structured details retain their meaning."""
    dispatcher, operations = backend
    operations.fetch.side_effect = OperationError.from_code("InvalidParameter", PRIVATE_VALUE, details=details)
    response = _call(dispatcher, Method.CRAFT_FETCH, {"craft_uri": str(RPC_URI)})
    assert response["error"]["code"] == INVALID_PARAMS
    expected = details.model_dump(by_alias=True, exclude_none=True) if details else {"reason": "invalid_value"}
    assert response["error"]["data"] == expected
    assert PRIVATE_VALUE not in json.dumps(response)
    operations.fetch.assert_called_once()


def test_backend_pointer_stops_at_a_declared_field(backend: tuple[Dispatcher, Mock]) -> None:
    """Only declared parameter locations reach the client through backend errors."""
    dispatcher, operations = backend
    operations.publish.side_effect = OperationError.from_code(
        "InvalidParameter", "cannot publish", details=ErrorDetails(parameter=f"/revision/assets/{PRIVATE_VALUE}/text")
    )
    data = parameter_response(dispatcher, Method.CRAFT_PUBLISH, valid_params(Method.CRAFT_PUBLISH))
    assert data == {"reason": "invalid_value", "parameter": "/revision/assets"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda params: params | {"craft_uri": None}, "null_not_allowed"),
        (lambda params: params | {"unexpected": True}, "unknown_parameter"),
    ],
)
def test_mutation_parameter_errors_precede_the_write(
    backend: tuple[Dispatcher, Mock], change: object, reason: str
) -> None:
    """Every invalid-params rejection of a write happens before the write, so it is final."""
    dispatcher, operations = backend
    data = parameter_response(dispatcher, Method.CRAFT_PUBLISH, change(valid_params(Method.CRAFT_PUBLISH)))
    assert data["reason"] == reason
    assert operations.mock_calls == []


@pytest.mark.parametrize("method", [Method.CRAFT_PUBLISH, Method.CRAFT_FETCH])
def test_positional_parameters_are_rejected_before_any_operation(backend: tuple[Dispatcher, Mock], method: str) -> None:
    """A read and a write sent without named parameters fail the same way, with no outcome."""
    dispatcher, operations = backend
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": []}).encode()
    response = dispatch_line(dispatcher, raw)
    assert isinstance(response, dict)
    assert response["error"]["data"] == {"reason": "named_parameters_required"}
    assert operations.mock_calls == []
