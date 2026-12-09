"""Reusable RPC dispatch, operation discovery, framing, and contract generation."""

import json
from dataclasses import replace
from io import BytesIO
from unittest.mock import Mock

import pytest
from helpers import RPC_METADATA as METADATA
from helpers import RPC_STORE as STORE
from helpers import RPC_URI as URI
from helpers import STAMP, BackendStub, RpcResolution, RpcRetrieval, build_revision
from pydantic import TypeAdapter, ValidationError

from csp_sdk.backend import (
    Backend,
    BackendOperations,
    LifecycleClear,
    MutationResult,
    SearchRequest,
    SearchResult,
    StoreAudience,
    StoreSearchHit,
    UriPrefixAddressing,
)
from csp_sdk.errors import (
    ErrorDetails,
    NotFoundError,
    OperationError,
    PermissionDeniedError,
    ReadOnlyError,
    UnavailableError,
)
from csp_sdk.model import encode_index
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import MAX_FILE_BYTES, dump
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File, catalog_entry, verify_revision
from csp_sdk.rpc import _requests as requests
from csp_sdk.rpc import _results as results
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.rpc.errors import ContractViolationError
from csp_sdk.rpc.wire import MAX_BATCH_ITEMS, MAX_MESSAGE_BYTES, decode_fetch, encode_publication
from csp_sdk.server import serve_streams
from csp_sdk.testing import check_retrieval
from csp_sdk.toolbox.literal_search import LiteralSearch

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
INVALID_PARAMS = -32602
METHOD_NOT_FOUND = -32601
INTERNAL_ERROR = -32603
RESPONSE_ID = 2
NOT_FOUND = 1001
UNSUPPORTED_SPEC_VERSION = 1005
INVALID_STORED_DATA = 1008


@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("notifications", [False, True])
def test_batch_limit_precedes_every_dispatch(
    operations: BackendOperations, monkeypatch: pytest.MonkeyPatch, extra: int, *, notifications: bool
) -> None:
    """Reject the entire oversized frame without partially applying its calls."""
    dispatcher = Dispatcher(_bind(operations))
    invoke = Mock(return_value={})
    monkeypatch.setattr(dispatcher, "call", invoke)
    request = {"jsonrpc": "2.0", "method": "rpc.discover", **({} if notifications else {"id": 1})}
    response = dispatch_line(dispatcher, json.dumps([request] * (MAX_BATCH_ITEMS + extra)).encode())
    if extra:
        assert response == {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": INVALID_REQUEST, "message": "Invalid Request"},
        }
        invoke.assert_not_called()
    else:
        assert invoke.call_count == MAX_BATCH_ITEMS
        assert response is None if notifications else len(response) == MAX_BATCH_ITEMS


def test_maximum_file_with_json_escaping_survives_stdio(operations: BackendOperations) -> None:
    """Transfer a maximum-size text file losslessly despite sixfold JSON escaping."""
    content = b"\x1b" * MAX_FILE_BYTES
    path = "references/terminal.txt"
    backend = replace(operations, fetch_file=Mock(return_value=File(path, content)))
    uri = replace(URI, digest=operations.fetch(URI).index.default_revision_digest)
    request = (
        dump(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "crafts/assets/fetch",
                "params": {"craft_uri": str(uri), "path": path},
            }
        )
        + b"\n"
    )
    destination = BytesIO()
    serve_streams(_bind(backend), BytesIO(request), destination, strict=True)
    frame = destination.getvalue()
    assert 6 * len(content) <= len(frame) <= MAX_MESSAGE_BYTES
    assert json.loads(frame)["result"]["asset"]["text"].encode() == content


@pytest.fixture
def operations() -> BackendOperations:
    """Provide a backend whose only implemented operations are retrieval and resolution."""
    return BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve)


def _bind(operations: BackendOperations) -> Backend:
    return BackendStub(operations=operations, addressing=UriPrefixAddressing("csp+demo://"))


def _call(dispatcher: Dispatcher, method: str, params: object) -> dict:
    response = dispatch_line(dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))
    assert isinstance(response, dict)
    return response


def contract_cases() -> dict:
    """Exercise every registered operation for the JavaScript OpenRPC conformance checks."""
    operations = BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve)
    fetched = operations.fetch(URI)
    publication = Mock(spec=BackendOperations)
    mutation = MutationResult(URI, fetched.index.default_revision_digest, fetched.index)
    publication.publish.return_value = mutation
    publication.update.return_value = mutation
    lifecycle = Mock(spec=BackendOperations)
    lifecycle.deprecate.return_value = mutation
    lifecycle.revoke.return_value = mutation
    search = Mock(spec=BackendOperations)
    revision = verify_revision(fetched.files, fetched.index.default_revision_digest)
    entry = parse_summary(dump(catalog_entry(str(STORE), fetched.index, revision)))

    def search_result(request: SearchRequest) -> SearchResult:
        hit, skipped = LiteralSearch(request).scan(
            entry, verify_revision(fetched.files, fetched.index.default_revision_digest)
        )
        return SearchResult((hit,) if hit is not None else (), skipped=skipped)

    search.search.side_effect = search_result
    dispatcher = Dispatcher(
        _bind(
            replace(
                operations,
                publish=publication.publish,
                update=publication.update,
                deprecate=lifecycle.deprecate,
                revoke=lifecycle.revoke,
                search=search.search,
                search_stores=lambda _: (StoreSearchHit(STORE),),
                whoami=lambda _: "example.org/alice",
                fetch_file=lambda _uri, path: File(path, b"Example asset.\n"),
            )
        )
    )
    publish = {"craft_uri": str(URI), **encode_publication(fetched.files)}
    clear = {"reason": "Review complete"}
    state = {"reason": "Review", "replaced_by": [str(URI)]}
    cases = [
        ("rpc.discover", {}),
        ("auth/whoami", {"store_uri_prefix": "csp+demo://team/"}),
        ("stores/resolve", {"store_uri": str(STORE)}),
        ("stores/search", {"limit": 1, "store_uri_prefix": "csp+demo://"}),
        ("crafts/fetch", {"craft_uri": str(URI)}),
        (
            "crafts/assets/fetch",
            {
                "craft_uri": str(replace(URI, digest=fetched.index.default_revision_digest)),
                "path": "references/example.md",
            },
        ),
        ("crafts/publish", publish),
        (
            "crafts/update",
            {**publish, "expected_index_digest": fetched.index.digest},
        ),
        ("crafts/search", {"store_uris": [str(STORE)], "filters": {"kind": "procedure"}, "limit": 1}),
        ("crafts/search", {"query": {"text": "bound"}, "target": "content"}),
        (
            "crafts/search",
            {"query": {"text": "Bound", "match": "phrase", "case_sensitive": True}, "target": "metadata"},
        ),
    ]
    for method, uri, fields in [
        ("crafts/undeprecate", URI, clear),
        ("crafts/revisions/unrevoke", replace(URI, digest=fetched.index.default_revision_digest), clear),
        ("crafts/deprecate", URI, state),
        ("crafts/revisions/revoke", replace(URI, digest=fetched.index.default_revision_digest), state),
    ]:
        cases.append((method, {"craft_uri": str(uri), **fields, "expected_index_digest": fetched.index.digest}))
    exchanges = []
    for method, params in cases:
        response = _call(dispatcher, method, params)
        assert "result" in response, response
        exchanges.append({"method": method, "params": params, "result": response["result"]})
    return {"document": dispatcher.discover(), "exchanges": exchanges}


def test_versions_appear_on_complete_stored_documents() -> None:
    """Complete Craft documents carry their versions in read and write results."""

    def check(value: object) -> None:
        if isinstance(value, dict):
            assert "csp_spec" not in value
            for item in value.values():
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)

    for exchange in contract_cases()["exchanges"]:
        if exchange["method"] == "crafts/fetch":
            result = exchange["result"]
            assert result["craft"]["revision"]["manifest"]["csp_spec"] == "0.19.0"
            assert result["craft"]["revision"]["metadata"]["csp_spec"] == "0.19.0"
            assert result["craft"]["index"]["csp_spec"] == "0.19.0"
        elif exchange["method"] in {
            "crafts/publish",
            "crafts/update",
            "crafts/deprecate",
            "crafts/undeprecate",
            "crafts/revisions/revoke",
            "crafts/revisions/unrevoke",
        }:
            assert exchange["result"]["craft"]["index"]["csp_spec"] == "0.19.0"
        elif exchange["method"] != "rpc.discover":
            check(exchange["result"])


class TestDiscovery:
    """Advertised operations match actual operation composition."""

    def test_only_implemented_operations_are_advertised(self, operations: BackendOperations) -> None:
        """A read-only third-party backend exposes no mutation or search stubs."""
        dispatcher = Dispatcher(_bind(operations))
        document = _call(dispatcher, "rpc.discover", {})["result"]
        assert document["openrpc"] == "1.4.1"
        assert document["info"]["version"] == "0.19.0"
        assert {method["name"] for method in document["methods"]} == {
            "rpc.discover",
            "crafts/fetch",
            "crafts/assets/fetch",
            "stores/resolve",
        }
        assert _call(dispatcher, "crafts/publish", {})["error"]["code"] == METHOD_NOT_FOUND

    def test_limits_are_advertised(self, operations: BackendOperations) -> None:
        """Discovery states the limits the server enforces, enough to carry a maximal revision."""
        dispatcher = Dispatcher(_bind(operations))
        limits = _call(dispatcher, "rpc.discover", {})["result"]["x-csp-limits"]
        assert limits == {"max_message_bytes": MAX_MESSAGE_BYTES, "max_batch_items": MAX_BATCH_ITEMS}

    def test_retrieval_requires_resolution_over_rpc(self, operations: BackendOperations) -> None:
        """Missing canonical store metadata prevents a misleading server startup."""
        with pytest.raises(ValueError, match="requires resolve"):
            Dispatcher(_bind(replace(operations, resolve=None)))

    def test_request_model_controls_discovery_and_dispatch(self, operations: BackendOperations) -> None:
        """A required parameter added to a registration is advertised and enforced immediately."""

        class TaggedFetch(requests.Fetch):
            tag: str

        dispatcher = Dispatcher(_bind(operations))
        dispatcher.methods["crafts/fetch"] = replace(dispatcher.methods["crafts/fetch"], request=TaggedFetch)
        method = next(m for m in dispatcher.discover()["methods"] if m["name"] == "crafts/fetch")
        assert {p["name"] for p in method["params"] if p["required"]} == {"craft_uri", "tag"}
        assert _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI)})["error"]["code"] == INVALID_PARAMS
        assert "result" in _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI), "tag": "reviewed"})

    def test_response_model_controls_discovery_and_dispatch(self, operations: BackendOperations) -> None:
        """An output that violates the advertised result model fails safely after invocation."""

        class TaggedResult(results.Fetch):
            tag: str

        dispatcher = Dispatcher(_bind(operations))
        dispatcher.methods["crafts/fetch"] = replace(
            dispatcher.methods["crafts/fetch"], response=TypeAdapter(TaggedResult)
        )
        method = next(m for m in dispatcher.discover()["methods"] if m["name"] == "crafts/fetch")
        assert "tag" in method["result"]["schema"]["required"]
        assert _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI)})["error"]["code"] == INTERNAL_ERROR

    def test_registry_controls_advertised_methods(self, operations: BackendOperations) -> None:
        """Removing a registration removes the callable method and its discovery entry together."""
        dispatcher = Dispatcher(_bind(operations))
        del dispatcher.methods["crafts/fetch"]
        assert "crafts/fetch" not in {m["name"] for m in dispatcher.discover()["methods"]}
        assert _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI)})["error"]["code"] == METHOD_NOT_FOUND

    def test_undeclared_application_error_is_internal(self, operations: BackendOperations) -> None:
        """A backend cannot expose an application error absent from its advertised method contract."""
        retrieval = Mock(spec=RpcRetrieval)
        retrieval.fetch.side_effect = ReadOnlyError("private")
        dispatcher = Dispatcher(_bind(replace(operations, fetch=retrieval.fetch)))
        error = _call(dispatcher, "crafts/fetch", {"craft_uri": str(URI)})["error"]
        assert (error["code"], error["message"]) == (INTERNAL_ERROR, "Internal error")
        assert set(error["data"]) == {"diagnostic_id"}
        with pytest.raises(ContractViolationError, match="ReadOnly"):
            Dispatcher(_bind(replace(operations, fetch=retrieval.fetch)), strict=True).call(
                "crafts/fetch", {"craft_uri": str(URI)}
            )


class TestRequests:
    """Validate envelopes and named parameters before reaching backend code."""

    @pytest.mark.parametrize("params", [{"craft_uri": str(URI), "extra": 1}, {"craft_uri": None}, [str(URI)], {}])
    def test_invalid_params(self, operations: BackendOperations, params: object) -> None:
        """Reject missing, extra, wrongly typed, and positional arguments."""
        assert (
            _call(
                Dispatcher(_bind(operations)),
                "crafts/fetch",
                params,
            )["error"]["code"]
            == INVALID_PARAMS
        )

    def test_invalid_store_scope_on_other_method_has_no_pointer(self, operations: BackendOperations) -> None:
        """Request pointers name only parameters declared by the operation."""
        error = _call(Dispatcher(_bind(operations)), "crafts/fetch", {"craft_uri": str(URI), "store_uris": [None]})[
            "error"
        ]
        assert error == {"code": INVALID_PARAMS, "message": "Invalid params", "data": {"reason": "null_not_allowed"}}

    @pytest.mark.parametrize("identity", [None, "", "request-1", 0, -1, 1.5])
    def test_ids_are_echoed(self, operations: BackendOperations, identity: object) -> None:
        """Null and fractional numeric IDs are discouraged but legal JSON-RPC identifiers."""
        request = {"jsonrpc": "2.0", "id": identity, "method": "rpc.discover"}
        response = dispatch_line(
            Dispatcher(_bind(operations)),
            dump(request),
        )
        assert isinstance(response, dict)
        assert response["id"] == identity
        assert type(response["id"]) is type(identity)
        assert "result" in response

    def test_mixed_batch(self, operations: BackendOperations) -> None:
        """Batch replies correlate calls and invalid members while omitting notifications."""
        requests = [
            {"jsonrpc": "2.0", "id": "a", "method": "rpc.discover"},
            {"jsonrpc": "2.0", "method": "missing"},
            1,
            {"jsonrpc": "2.0", "id": 2, "method": "missing"},
            {"jsonrpc": "2.0", "id": 3, "method": "crafts/fetch", "params": {}},
        ]
        response = dispatch_line(
            Dispatcher(_bind(operations)),
            json.dumps(requests).encode(),
        )
        assert isinstance(response, list)
        assert [reply["id"] for reply in response] == ["a", None, 2, 3]
        assert "result" in response[0]
        assert [reply["error"]["code"] for reply in response[1:]] == [INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS]

    @pytest.mark.parametrize("method", [[], {}])
    def test_structured_method_does_not_abort_batch(self, operations: BackendOperations, method: object) -> None:
        """Malformed method values receive an error while a valid sibling still completes."""
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": method},
            {"jsonrpc": "2.0", "id": RESPONSE_ID, "method": "crafts/fetch", "params": {"craft_uri": str(URI)}},
        ]
        response = dispatch_line(Dispatcher(_bind(operations)), json.dumps(batch).encode())
        assert isinstance(response, list)
        assert [reply["id"] for reply in response] == [None, RESPONSE_ID]
        assert response[0]["error"]["code"] == INVALID_REQUEST
        assert "result" in response[1]

    @pytest.mark.parametrize("params", [None, 1, "text", True])
    def test_scalar_params_invalidate_request(self, operations: BackendOperations, params: object) -> None:
        """The JSON-RPC envelope permits only structured params."""
        assert (
            _call(
                Dispatcher(_bind(operations)),
                "rpc.discover",
                params,
            )["error"]["code"]
            == INVALID_REQUEST
        )

    def test_duplicate_member_in_batch_is_parse_error(self, operations: BackendOperations) -> None:
        """A batch cannot bypass the parser's duplicate-member guard."""
        response = dispatch_line(
            Dispatcher(_bind(operations)),
            b'[{"jsonrpc":"2.0","id":1,"id":2}]',
        )
        assert isinstance(response, dict)
        assert response["error"]["code"] == PARSE_ERROR

    @pytest.mark.parametrize(
        "raw", [b"null", b"[]", b"1", b'"text"', b'{"jsonrpc":"2.0","id":true,"method":"rpc.discover"}']
    )
    def test_invalid_envelopes(self, operations: BackendOperations, raw: bytes) -> None:
        """Valid JSON without a valid JSON-RPC request receives Invalid Request."""
        response = dispatch_line(Dispatcher(_bind(operations)), raw)
        assert response is not None
        assert response["error"]["code"] == INVALID_REQUEST

    @pytest.mark.parametrize("raw", [b"{", b'{"id":1,"id":2}', b"\xef\xbb\xbf{}", b'{"params":' + b"[" * 2000])
    def test_invalid_json(self, operations: BackendOperations, raw: bytes) -> None:
        """Syntax errors, duplicate keys, BOMs, and excessive nesting never invoke operations."""
        response = dispatch_line(Dispatcher(_bind(operations)), raw)
        assert response is not None
        assert response["error"]["code"] == PARSE_ERROR

    def test_cross_scheme_request(self, operations: BackendOperations) -> None:
        """A process registered for one scheme never receives another scheme's address."""
        result = _call(
            Dispatcher(_bind(operations)),
            "crafts/fetch",
            {"craft_uri": str(URI).replace("demo:", "other:")},
        )
        assert result["error"]["code"] == INVALID_PARAMS

    def test_removed_conditional_read_rejected(self, operations: BackendOperations) -> None:
        """Removed conditional-read fields are invalid even when null."""
        result = _call(
            Dispatcher(_bind(operations)),
            "stores/resolve",
            {"store_uri": str(STORE), "ifNoneMatch": None},
        )
        assert result["error"]["code"] == INVALID_PARAMS

    def test_private_backend_diagnostics_are_not_returned(self, operations: BackendOperations) -> None:
        """Stable errors cross the boundary without backend credential-bearing messages."""
        response = _call(
            Dispatcher(_bind(operations)),
            "stores/resolve",
            {"store_uri": "csp+demo://other/store"},
        )
        assert response["error"] == {
            "code": 1003,
            "message": "permission-denied",
        }

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (PermissionDeniedError("private diagnostic"), 1003),
            (RuntimeError("private diagnostic"), -32603),
        ],
    )
    def test_handler_errors_are_sanitized(self, operations: BackendOperations, error: Exception, expected: int) -> None:
        """Callable failures expose stable error codes without private diagnostics."""
        backend = replace(operations, search=Mock(side_effect=error))
        reply = _call(
            Dispatcher(_bind(backend)),
            "crafts/search",
            {},
        )
        assert reply["error"]["code"] == expected
        assert "private diagnostic" not in json.dumps(reply)


class TestTransport:
    """Streaming behavior preserves frames and exact backend bytes."""

    @pytest.mark.parametrize("kind", ["result", "error"])
    @pytest.mark.parametrize("excess", [0, 1], ids=["exact-limit", "one-byte-over"])
    def test_response_frame_limit_includes_newline(
        self, operations: BackendOperations, monkeypatch: pytest.MonkeyPatch, kind: str, excess: int
    ) -> None:
        """Include the terminating newline in successful and fallback frame bounds."""
        identity = "😀-\ud800"
        request = {"jsonrpc": "2.0", "id": identity, "method": "rpc.discover"}
        expected = {"jsonrpc": "2.0", "id": identity}
        expected[kind] = (
            Dispatcher(_bind(operations)).discover()
            if kind == "result"
            else {"code": INTERNAL_ERROR, "message": "Response exceeds transport limit"}
        )
        frame = (
            json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode("utf-8", errors="backslashreplace")
            + b"\n"
        )
        maximum = len(frame) - excess
        monkeypatch.setattr("csp_sdk.server.MAX_MESSAGE_BYTES", maximum)
        output = BytesIO()
        serve_streams(
            _bind(operations),
            BytesIO(json.dumps(request).encode() + b"\n"),
            output,
        )
        raw = output.getvalue()
        assert len(raw) <= maximum
        if kind == "error" and excess:
            assert raw == b""
        else:
            assert raw.endswith(b"\n")
            assert raw.count(b"\n") == 1
            reply = json.loads(raw)
            assert reply["id"] == identity
            assert ("result" in reply) == (kind == "result" and not excess)

    @pytest.mark.parametrize("batch", [False, True])
    @pytest.mark.parametrize(("length", "fits"), [(128, True), (300, False)], ids=["fits", "oversized"])
    def test_unicode_response_respects_utf8_byte_limit(
        self, operations: BackendOperations, monkeypatch: pytest.MonkeyPatch, length: int, *, batch: bool, fits: bool
    ) -> None:
        """Bound literal UTF-8 response bytes independently of character counts."""
        maximum = 1024
        monkeypatch.setattr("csp_sdk.server.MAX_MESSAGE_BYTES", maximum)
        text = "😀" * length + "\n雪"
        path = "references/reference.md"
        backend = replace(operations, fetch_file=Mock(return_value=File(path, text.encode("utf-8"))))
        uri = replace(URI, digest=operations.fetch(URI).index.default_revision_digest)
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "crafts/assets/fetch",
            "params": {"craft_uri": str(uri), "path": path},
        }
        message = [request] if batch else request
        output = BytesIO()
        serve_streams(
            _bind(backend),
            BytesIO(json.dumps(message).encode() + b"\n"),
            output,
        )
        raw = output.getvalue()
        response = json.loads(raw)
        reply = response[0] if batch else response
        assert reply["id"] == request["id"]
        assert isinstance(response, list) == batch
        assert raw.endswith(b"\n")
        assert raw.count(b"\n") == 1
        assert len(raw) <= maximum
        if fits:
            assert reply["result"] == {"asset": {"size": len(text.encode("utf-8")), "text": text}}
            assert "😀".encode() in raw
        else:
            assert len(text) < maximum < len(text.encode("utf-8"))
            assert reply["error"]["code"] == INTERNAL_ERROR

    @pytest.mark.parametrize("batch", [False, True])
    @pytest.mark.parametrize("method", ["rpc.discover", "missing"])
    def test_escaped_surrogate_ids_preserve_stream(
        self, operations: BackendOperations, method: str, *, batch: bool
    ) -> None:
        """Echo escaped string IDs without losing sibling or subsequent responses."""
        request = {"jsonrpc": "2.0", "id": "before-\ud800-\udfff-after", "method": method}
        sibling = {"jsonrpc": "2.0", "id": "sibling", "method": "rpc.discover"}
        following = {"jsonrpc": "2.0", "id": "following", "method": "rpc.discover"}
        message = [request, sibling] if batch else request
        source = BytesIO(json.dumps(message).encode() + b"\n" + json.dumps(following).encode() + b"\n")
        output = BytesIO()

        serve_streams(_bind(operations), source, output)

        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        first = replies[0][0] if batch else replies[0]
        assert first["id"] == request["id"]
        assert ("result" in first) == (method == "rpc.discover")
        if method == "missing":
            assert first["error"]["code"] == METHOD_NOT_FOUND
        if batch:
            assert replies[0][1]["id"] == sibling["id"]
            assert "result" in replies[0][1]
        assert replies[1]["id"] == following["id"]
        assert "result" in replies[1]

    def test_fetch_roundtrip_and_shared_backend_check(self, operations: BackendOperations) -> None:
        """The portable conformance helper and wire consumer verify the same complete revision."""
        verified = check_retrieval(BackendStub(operations, addressing=UriPrefixAddressing("csp+demo://")), URI)
        result = _call(
            Dispatcher(_bind(operations)),
            "crafts/fetch",
            {"craft_uri": str(URI)},
        )["result"]
        fetched = decode_fetch(result, URI, lambda uri, path: operations.fetch(uri).files.get(path))
        assert {f.path: f for f in fetched.files.files} == {f.path: f for f in verified.files.files}
        assert fetched.index.default_revision_digest == verified.digest

    def test_resolve_complete_metadata_on_every_read(self, operations: BackendOperations) -> None:
        """Every resolution returns the metadata object and observed audience."""
        dispatcher = Dispatcher(_bind(operations))
        result = _call(dispatcher, "stores/resolve", {"store_uri": str(STORE)})["result"]
        assert result["store"]["metadata"] == {
            key: value for key, value in json.loads(METADATA).items() if key != "csp_spec"
        }
        assert set(result) == {"store"}
        assert set(result["store"]) == {"metadata", "metadata_digest", "audience"}
        repeated = _call(dispatcher, "stores/resolve", {"store_uri": str(STORE)})
        assert repeated["result"] == result
        assert "snapshot" not in result
        assert "unchanged" not in result

    def test_notification_produces_no_output(self, operations: BackendOperations) -> None:
        """A notification never injects an unsolicited response into the client stream."""
        request = dump({"jsonrpc": "2.0", "method": "rpc.discover"}) + b"\n"
        request += dump({"jsonrpc": "2.0", "id": 2, "method": "rpc.discover"}) + b"\n"
        output = BytesIO()
        serve_streams(_bind(operations), BytesIO(request), output)
        assert len(output.getvalue().splitlines()) == 1
        assert json.loads(output.getvalue())["id"] == RESPONSE_ID

    def test_unterminated_frame_closes_stream(self, operations: BackendOperations) -> None:
        """A complete JSON document still requires the negotiated newline delimiter."""
        output = BytesIO()
        serve_streams(
            _bind(operations),
            BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"rpc.discover"}'),
            output,
        )
        assert json.loads(output.getvalue())["error"]["code"] == PARSE_ERROR

    def test_batches_preserve_frame_and_notification_rules(self, operations: BackendOperations) -> None:
        """An all-notification batch is silent; a one-call batch retains its array envelope."""
        batches = [
            [{"jsonrpc": "2.0", "method": "rpc.discover"}, {"jsonrpc": "2.0", "method": "missing"}],
            [{"jsonrpc": "2.0", "id": 1, "method": "rpc.discover"}],
        ]
        source = BytesIO(b"".join(json.dumps(batch).encode() + b"\n" for batch in batches))
        output = BytesIO()
        serve_streams(_bind(operations), source, output)
        assert len(output.getvalue().splitlines()) == 1
        response = json.loads(output.getvalue())
        assert isinstance(response, list)
        assert len(response) == 1
        assert response[0]["id"] == 1

    @pytest.mark.parametrize(
        "failure",
        [RuntimeError("private dependency detail"), ReadOnlyError("private dependency detail")],
        ids=["unexpected", "unlisted"],
    )
    def test_fetch_batch_scope_failure_before_dispatch(
        self, operations: BackendOperations, failure: Exception, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Keep request IDs and share the diagnostic for one withheld scope failure."""
        fetch = Mock()
        backend = replace(operations, fetch=fetch, fetch_scope=Mock(side_effect=failure))
        request = {"jsonrpc": "2.0", "method": "crafts/fetch", "params": {"craft_uri": str(URI)}}
        batch = [request | {"id": 1}, request, request | {"id": 2}]
        response = dispatch_line(Dispatcher(_bind(backend)), json.dumps(batch).encode())

        assert isinstance(response, list)
        assert [reply["id"] for reply in response] == [1, 2]
        error = response[0]["error"]
        assert response[1]["error"] == error
        assert error["code"] == INTERNAL_ERROR
        assert error["message"] == "Internal error"
        assert set(error["data"]) == {"diagnostic_id"}
        assert error["data"]["diagnostic_id"] in caplog.text
        assert "private dependency detail" not in caplog.text
        fetch.assert_not_called()

    @pytest.mark.parametrize("extra_details", [{}, {"retry_after": 10}], ids=["valid", "redacted"])
    def test_fetch_batch_scope_failure_respects_each_method_contract(
        self, operations: BackendOperations, extra_details: dict, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A shared failure keeps each method's allowed code and correlates any redactions."""
        digest = operations.fetch(URI).index.default_revision_digest
        failure = OperationError.from_code(
            "Revoked",
            "private dependency detail",
            details=ErrorDetails(default_revision_digest=digest, **extra_details),
        )
        backend = replace(operations, fetch_file=Mock(), fetch_scope=Mock(side_effect=failure))
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": "crafts/fetch", "params": {"craft_uri": str(URI)}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "crafts/assets/fetch",
                "params": {"craft_uri": str(replace(URI, digest=digest)), "path": "notes.txt"},
            },
        ]
        response = dispatch_line(Dispatcher(_bind(backend)), dump(batch))

        assert isinstance(response, list)
        fetch, asset = (reply["error"] for reply in response)
        assert asset["code"] == INTERNAL_ERROR
        assert asset["message"] == "Internal error"
        assert set(asset["data"]) == {"diagnostic_id"}
        diagnostic_id = asset["data"]["diagnostic_id"]
        assert diagnostic_id in caplog.text
        expected = {"default_revision_digest": digest}
        if extra_details:
            expected["diagnostic_id"] = diagnostic_id
        assert fetch == {"code": 1012, "message": "revoked", "data": expected}

    @pytest.mark.parametrize("batch", [False, True])
    def test_oversized_results_preserve_ids(
        self, operations: BackendOperations, monkeypatch: pytest.MonkeyPatch, *, batch: bool
    ) -> None:
        """Bounded transport failures retain each call's correlation and batch envelope."""
        monkeypatch.setattr("csp_sdk.server.MAX_MESSAGE_BYTES", 400)
        request = {"jsonrpc": "2.0", "id": 1, "method": "rpc.discover"}
        message = [request, {**request, "id": 2}] if batch else request
        output = BytesIO()
        serve_streams(
            _bind(operations),
            BytesIO(json.dumps(message).encode() + b"\n"),
            output,
        )
        response = json.loads(output.getvalue())
        assert isinstance(response, list) == batch
        replies = response if batch else [response]
        assert [reply["id"] for reply in replies] == ([1, 2] if batch else [1])
        assert all(reply["error"]["code"] == INTERNAL_ERROR for reply in replies)


class TestMutations:
    """Malformed requests do not run writes, and failed acknowledgements are retryable."""

    @pytest.mark.parametrize("method", ["crafts/deprecate", "crafts/revisions/revoke"])
    def test_lifecycle_rejects_caller_event_time(self, operations: BackendOperations, method: str) -> None:
        """Event time belongs to the backend's committed lifecycle record."""
        fetched = operations.fetch(URI)
        handler = Mock()
        uri = replace(URI, digest=fetched.index.default_revision_digest) if method == "crafts/revisions/revoke" else URI
        backend = replace(operations, deprecate=handler, revoke=handler)
        reply = _call(
            Dispatcher(_bind(backend)),
            method,
            {
                "craft_uri": str(uri),
                "expected_index_digest": fetched.index.digest,
                "at": STAMP,
                "reason": "Retired",
            },
        )
        assert reply["error"]["code"] == INVALID_PARAMS
        handler.assert_not_called()

    @pytest.fixture
    def publication(self, operations: BackendOperations) -> Mock:
        """Record invocation and return a structurally valid mutation acknowledgement."""
        response = operations.fetch(URI)
        handlers = Mock(spec=BackendOperations)
        handlers.publish.return_value = MutationResult(URI, response.index.default_revision_digest, response.index)
        handlers.update.return_value = handlers.publish.return_value
        return handlers

    @pytest.fixture
    def publish_params(self, operations: BackendOperations) -> dict:
        """Submit authored files."""
        return {
            "craft_uri": str(URI),
            **encode_publication(operations.fetch(URI).files),
        }

    def test_malformed_rpc_input_never_reaches_handler(self, operations: BackendOperations) -> None:
        """Malformed publication parameters cannot invoke the supplied callback."""
        handler = Mock()
        backend = replace(operations, publish=handler)
        reply = _call(
            Dispatcher(_bind(backend)),
            "crafts/publish",
            {"craft_uri": "bad"},
        )
        assert reply["error"]["code"] == INVALID_PARAMS
        handler.assert_not_called()

    @pytest.mark.parametrize("content", ["!", "YQ=", "YQ==="])
    def test_invalid_bytes_never_reach_publication(
        self, operations: BackendOperations, publication: Mock, publish_params: dict, content: str
    ) -> None:
        """Invalid or noncanonical Base64 fails before any backend mutation."""
        publish_params["revision"]["assets"] = {"references/example.bin": {"base64": content}}
        response = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            "crafts/publish",
            publish_params,
        )
        assert response["error"]["code"] == INVALID_PARAMS
        publication.publish.assert_not_called()

    @pytest.mark.parametrize("with_digest", [False, True])
    def test_publication_bytes_are_preserved(
        self, operations: BackendOperations, publication: Mock, publish_params: dict, *, with_digest: bool
    ) -> None:
        """A successful request passes exactly the complete revision to the injected operation."""
        if with_digest:
            publish_params["expected_revision_digest"] = operations.fetch(URI).index.default_revision_digest
        response = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            "crafts/publish",
            publish_params,
        )
        committed = publication.publish.return_value.index
        assert response["result"] == {"craft": {"index": committed.document(), "index_digest": committed.digest}}
        publication.publish.assert_called_once_with(URI, operations.fetch(URI).files, None)

    @pytest.mark.parametrize("method", ["crafts/publish", "crafts/update"])
    def test_upload_preserves_file_metadata(
        self, operations: BackendOperations, publication: Mock, method: str
    ) -> None:
        """The manifest preserves executable scripts and non-executable shell files."""
        files, selected = build_revision(
            extra=(
                File("references/run.sh", b"#!/bin/sh\necho ok\n", executable=True),
                File("references/plain.sh", b"echo plain\r\n"),
                File("references/image.png", b"\x89PNG\x00\xff"),
                File("references/empty", b""),
            )
        )
        fetched = operations.fetch(URI)
        document = fetched.index.document()
        document["revisions"] = {selected: document["revisions"][fetched.index.default_revision_digest]}
        document["default_revision_digest"] = selected
        handler = publication.publish if method == "crafts/publish" else publication.update
        handler.return_value = MutationResult(URI, selected, encode_index(document, STORE))
        encoded = encode_publication(files)
        params = {"craft_uri": str(URI), **encoded}
        if method == "crafts/update":
            params["expected_index_digest"] = operations.fetch(URI).index.digest
        reply = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            method,
            params,
        )
        committed = handler.return_value.index
        assert reply["result"] == {"craft": {"index": committed.document(), "index_digest": committed.digest}}
        received = handler.call_args.args[1]
        assert {file.path: file for file in received.files} == {file.path: file for file in files.files}

    @pytest.mark.parametrize(
        "scenario",
        [(method, fault) for method in ("crafts/publish", "crafts/update") for fault in ("manifest", "digest")],
    )
    def test_publication_rejects_manifest_or_mismatched_digest_before_write(
        self,
        operations: BackendOperations,
        publication: Mock,
        publish_params: dict,
        *,
        scenario: tuple[str, str],
    ) -> None:
        """Only generated manifests with the requested digest can reach storage."""
        method, fault = scenario
        if method == "crafts/update":
            publish_params["expected_index_digest"] = operations.fetch(URI).index.digest
        if fault == "manifest":
            publish_params["revision"]["assets"] = {"craft_manifest.json": {"text": "{}"}}
            reason = "invalid_file_paths"
        else:
            publish_params["expected_revision_digest"] = "sha256:" + "0" * 64
            reason = "manifest_digest_mismatch"
        response = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            method,
            publish_params,
        )
        code = INVALID_PARAMS if fault == "manifest" else 1006
        assert (response["error"]["code"], response["error"]["data"]["reason"]) == (code, reason)
        publication.publish.assert_not_called()
        publication.update.assert_not_called()

    @pytest.mark.parametrize("method", ["crafts/publish", "crafts/update"])
    def test_upload_requires_an_asset_map(
        self, operations: BackendOperations, publication: Mock, publish_params: dict, method: str
    ) -> None:
        """Reject an array where the binding requires an asset map."""
        publish_params["revision"]["assets"] = [{"path": "references/example.md", "text": "Example"}]
        if method == "crafts/update":
            publish_params["expected_index_digest"] = operations.fetch(URI).index.digest
        reply = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            method,
            publish_params,
        )
        assert reply["error"]["code"] == INVALID_PARAMS
        assert reply["error"]["data"] == {"parameter": "/revision/assets", "reason": "expected_object"}
        publication.publish.assert_not_called()
        publication.update.assert_not_called()

    def test_malformed_result_after_write_is_not_validation_rejection(
        self, operations: BackendOperations, publication: Mock, publish_params: dict
    ) -> None:
        """An invalid acknowledgement cannot establish whether the write committed."""
        publication.publish.return_value = replace(publication.publish.return_value, revision="sha256:" + "0" * 64)
        response = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            "crafts/publish",
            publish_params,
        )
        assert response["error"]["code"] == INTERNAL_ERROR
        assert set(response["error"]["data"]) == {"diagnostic_id"}
        assert "private" not in json.dumps(response)
        publication.publish.assert_called_once()

    def test_unconfirmed_operation_does_not_leak_private_diagnostics(
        self, operations: BackendOperations, publication: Mock, publish_params: dict
    ) -> None:
        """An unconfirmed mutation is a retryable Unavailable that the server never retries."""
        publication.publish.side_effect = UnavailableError("private backend diagnostic")
        response = _call(
            Dispatcher(_bind(replace(operations, publish=publication.publish, update=publication.update))),
            "crafts/publish",
            publish_params,
        )
        assert response["error"] == {"code": 1009, "message": "unavailable"}
        assert "private" not in json.dumps(response)
        publication.publish.assert_called_once()

    @pytest.mark.parametrize(
        ("method", "pinned"),
        [("crafts/undeprecate", False), ("crafts/revisions/unrevoke", True)],
    )
    def test_lifecycle_result_returns_committed_index(
        self, operations: BackendOperations, method: str, *, pinned: bool
    ) -> None:
        """Lifecycle calls use entity-specific methods and their exact acknowledgement shape."""
        response = operations.fetch(URI)
        uri = replace(URI, digest=response.index.default_revision_digest) if pinned else URI
        lifecycle = Mock(spec=BackendOperations)
        result = MutationResult(uri, response.index.default_revision_digest, response.index)
        lifecycle.deprecate.return_value = result
        lifecycle.revoke.return_value = result
        dispatcher = Dispatcher(_bind(replace(operations, deprecate=lifecycle.deprecate, revoke=lifecycle.revoke)))
        clear = LifecycleClear("Review complete")
        reply = _call(
            dispatcher,
            method,
            {"craft_uri": str(uri), "expected_index_digest": response.index.digest, **clear.document()},
        )
        assert reply["result"] == {"craft": {"index": response.index.document(), "index_digest": response.index.digest}}
        handler = lifecycle.revoke if pinned else lifecycle.deprecate
        handler.assert_called_once_with(uri, clear, response.index.digest)
        assert method in {operation["name"] for operation in dispatcher.discover()["methods"]}

    def test_search_failure_is_an_rpc_error(self, operations: BackendOperations) -> None:
        """A failed scope cannot appear as a successful empty catalog."""
        search = Mock(spec=BackendOperations)
        search.search.side_effect = UnavailableError("private diagnostic")
        reply = _call(
            Dispatcher(_bind(replace(operations, search=search.search))),
            "crafts/search",
            {},
        )
        assert reply["error"] == {"code": 1009, "message": "unavailable"}

    def test_search_defaults_and_bounded_response(self, operations: BackendOperations) -> None:
        """Defaults keep a keyword search request small and its coverage explicit."""
        search = Mock(spec=BackendOperations)
        search.search.return_value = SearchResult()
        reply = _call(
            Dispatcher(_bind(replace(operations, search=search.search))),
            "crafts/search",
            {"query": {"text": "Retry-After"}},
        )
        assert reply["result"] == {
            "hits": [],
            "skipped": [],
            "errors": [],
        }
        request = search.search.call_args.args[0]
        assert request.query.text == "Retry-After"
        assert not request.query.case_sensitive
        assert request.query.match == "keywords"
        assert request.target == "metadata"
        assert request.limit == SearchRequest().limit

    @pytest.mark.parametrize(
        ("value", "reason", "parameter"),
        [
            ([str(STORE), "invalid-uri"], "invalid_store_uri", "/store_uris/1"),
            ([str(STORE), "csp+other://example/store"], "backend_scope_mismatch", "/store_uris/1"),
            ([str(STORE), None], "null_not_allowed", "/store_uris/1"),
            ([str(STORE), {"unexpected": None}], "null_not_allowed", "/store_uris/1"),
            ([str(STORE), 1], "expected_string", "/store_uris/1"),
            ([str(STORE), str(STORE)], "duplicate_store_uris", "/store_uris"),
            (None, "null_not_allowed", "/store_uris"),
            ([], "out_of_range", "/store_uris"),
        ],
    )
    def test_search_invalid_scope_identifies_parameter(
        self, operations: BackendOperations, value: object, reason: str, parameter: str
    ) -> None:
        """Name the rejected position without exposing its value or querying stores."""
        search = Mock()
        dispatcher = Dispatcher(_bind(replace(operations, search=search)), strict=True)
        error = _call(dispatcher, "crafts/search", {"store_uris": value})["error"]

        assert error["code"] == INVALID_PARAMS
        assert error["data"]["reason"] == reason
        assert error["data"]["parameter"] == parameter
        assert set(error["data"]) <= {"reason", "parameter", "resource"}
        search.assert_not_called()

    @pytest.mark.parametrize(
        "params",
        [
            {"offset": 0},
            {"query": None},
            {"store_uris": None},
            {"cursor": "x"},
            {"query": "retry"},
            {"query": {"text": "x", "match": "semantic"}},
            {"query": {"text": "x", "match": "literal"}},
            {"query": {"text": "x", "mode": "keywords"}},
            {"query": {"text": "x", "mode": "literal"}},
            {"query": {"text": "a\nb"}},
            {"query": {"text": " \t\u2003"}},
            {"target": "reports"},
            {"query": {"text": "x", "case_sensitive": "false"}},
        ],
    )
    def test_search_rejects_unsupported_options(self, operations: BackendOperations, params: dict) -> None:
        """Reject incompatible contracts before invoking a backend."""
        search = Mock(spec=BackendOperations)
        reply = _call(
            Dispatcher(_bind(replace(operations, search=search.search))),
            "crafts/search",
            params,
        )
        assert reply["error"]["code"] == INVALID_PARAMS
        search.search.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [
        {"store_uri": []},
        {"store_uri": ""},
        {"store_uri": "csp+other://example/store"},
        {"store_uris": [str(STORE)]},
        {"store": str(STORE)},
        {"store_uri": str(STORE), "ifNoneMatch": "snapshot"},
        {"store_uri": str(STORE), "ifNoneMatch": {str(STORE): "snapshot"}},
    ],
)
def test_single_resolve_rejects_invalid_request_before_invocation(operations: BackendOperations, params: dict) -> None:
    """Reject legacy arrays, malformed addresses, and conditional tokens before reading."""
    resolution = Mock(spec=RpcResolution)
    dispatcher = Dispatcher(_bind(replace(operations, resolve=resolution.resolve)))
    assert _call(dispatcher, "stores/resolve", params)["error"]["code"] == INVALID_PARAMS
    resolution.resolve.assert_not_called()


def test_batch_fetches_keep_independent_outcomes(operations: BackendOperations) -> None:
    """A missing Craft does not discard successful calls before or after it."""
    fetched = operations.fetch(URI)
    pinned = replace(URI, digest=fetched.index.default_revision_digest)
    uris = [str(URI), str(URI).replace("example", "missing"), str(pinned)]
    batch = [{"jsonrpc": "2.0", "id": uri, "method": "crafts/fetch", "params": {"craft_uri": uri}} for uri in uris]
    replies = dispatch_line(Dispatcher(_bind(operations)), dump(batch))
    assert isinstance(replies, list)
    by_id = {reply["id"]: reply for reply in replies}
    assert set(by_id) == set(uris)
    assert "result" in by_id[uris[0]]
    assert "result" in by_id[uris[2]]
    assert by_id[uris[1]]["error"]["code"] == NOT_FOUND


@pytest.mark.parametrize(
    "params",
    [{"craft": str(URI)}, {"craft-uris": [str(URI)]}, {"craft_uri": []}, {"craft_uri": "invalid"}, {"craft_uri": None}],
)
def test_single_fetch_rejects_invalid_resource_before_invocation(operations: BackendOperations, params: dict) -> None:
    """The single-resource method rejects array and malformed URI inputs."""
    retrieval = Mock(spec=RpcRetrieval)
    reply = _call(
        Dispatcher(_bind(replace(operations, fetch=retrieval.fetch))),
        "crafts/fetch",
        params,
    )
    assert reply["error"]["code"] == INVALID_PARAMS
    retrieval.fetch.assert_not_called()


def test_batch_resolve_keeps_complete_results_and_independent_errors(operations: BackendOperations) -> None:
    """Each resolve call returns its complete summary or its own error."""
    other = StoreUri("csp+demo://other/store")
    first = operations.resolve(STORE)
    second = replace(first, store_metadata=METADATA.replace(str(STORE).encode(), str(other).encode()))
    resolution = Mock(spec=RpcResolution)
    resolution.resolve.side_effect = [first, NotFoundError("private"), second]
    stores = [STORE, StoreUri("csp+demo://missing/store"), other]
    requests = [
        {"jsonrpc": "2.0", "id": index, "method": "stores/resolve", "params": {"store_uri": str(store)}}
        for index, store in enumerate(stores)
    ]
    replies = dispatch_line(
        Dispatcher(_bind(replace(operations, resolve=resolution.resolve))),
        dump(requests),
    )
    by_id = {reply["id"]: reply for reply in replies}
    for index, result in ((0, first), (2, second)):
        assert by_id[index]["result"]["store"]["metadata"] == {
            key: value for key, value in json.loads(result.store_metadata).items() if key != "csp_spec"
        }
    assert by_id[1]["error"]["code"] == NOT_FOUND
    assert [call.args for call in resolution.resolve.call_args_list] == [(store,) for store in stores]


def test_single_fetch_failure_has_ordinary_rpc_error(operations: BackendOperations) -> None:
    """A single failed fetch has no nested outcome envelope."""
    reply = _call(
        Dispatcher(_bind(operations)),
        "crafts/fetch",
        {"craft_uri": str(URI).replace("example", "missing")},
    )
    assert reply["error"] == {"code": NOT_FOUND, "message": "not-found"}
    assert "result" not in reply


@pytest.mark.parametrize("content", [{"text": ""}, {"base64": ""}])
def test_fetch_schema_accepts_each_content_variant(content: dict) -> None:
    """Runtime discovery permits either representation, including empty content."""
    value = {"asset": {"size": 0, **content}}
    parsed = results.FETCH_ASSET.validate_python(value)
    assert parsed.model_dump(by_alias=True) == value


@pytest.mark.parametrize("content", [{}, {"text": "", "base64": ""}, {"text": None}, {"base64": None}])
def test_fetch_schema_requires_exactly_one_content_variant(content: dict) -> None:
    """Closed variants reject missing, competing, and null content fields."""
    with pytest.raises(ValidationError):
        results.FETCH_ASSET.validate_python({"asset": {"size": 0, **content}})


def test_resolve_returns_metadata_json_values(operations: BackendOperations) -> None:
    """Metadata values survive source formatting and Unicode without a content wrapper."""
    source = operations.resolve(STORE)
    metadata = dict(reversed(list(json.loads(source.store_metadata).items())))
    metadata["description"] = "Café e\u0301 雪"
    raw = b" \r\n" + json.dumps(metadata, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode() + b"\r\n"
    resolution = Mock(spec=RpcResolution)
    resolution.resolve.return_value = replace(source, store_metadata=raw)
    reply = _call(
        Dispatcher(_bind(replace(operations, resolve=resolution.resolve))),
        "stores/resolve",
        {"store_uri": str(STORE)},
    )
    assert reply["result"]["store"]["metadata"] == {key: value for key, value in metadata.items() if key != "csp_spec"}
    assert reply["result"]["store"]["audience"] == source.store_audience.model_dump()


def test_resolve_validates_source_version_before_projection(operations: BackendOperations) -> None:
    """Omitting the RPC version cannot hide an unsupported source document."""
    source = operations.resolve(STORE)
    metadata = json.loads(source.store_metadata)
    metadata["csp_spec"] = "99.0.0"
    resolution = Mock(spec=RpcResolution)
    resolution.resolve.return_value = replace(source, store_metadata=dump(metadata))
    reply = _call(
        Dispatcher(_bind(replace(operations, resolve=resolution.resolve))),
        "stores/resolve",
        {"store_uri": str(STORE)},
    )
    assert reply["error"]["code"] == UNSUPPORTED_SPEC_VERSION


def test_resolve_excludes_craft_state(operations: BackendOperations) -> None:
    """A populated store returns only its metadata object and observed audience."""
    before = _call(
        Dispatcher(_bind(operations)),
        "stores/resolve",
        {"store_uri": str(STORE)},
    )["result"]
    source = operations.resolve(STORE)
    resolution = Mock(spec=RpcResolution)
    resolution.resolve.return_value = replace(source, store_audience=StoreAudience(scope="public"))
    after = _call(
        Dispatcher(_bind(replace(operations, resolve=resolution.resolve))),
        "stores/resolve",
        {"store_uri": str(STORE)},
    )["result"]
    assert after == {"store": {**before["store"], "audience": {"scope": "public"}}}


@pytest.mark.parametrize("raw", [b"\xff", b"{"])
def test_resolve_rejects_invalid_backend_json(operations: BackendOperations, raw: bytes) -> None:
    """Invalid UTF-8 or JSON is a stored-data error, never a binary fallback."""
    source = operations.resolve(STORE)
    resolution = Mock(spec=RpcResolution)
    resolution.resolve.return_value = replace(source, store_metadata=raw)
    reply = _call(
        Dispatcher(_bind(replace(operations, resolve=resolution.resolve))),
        "stores/resolve",
        {"store_uri": str(STORE)},
    )
    assert reply["error"]["code"] == INVALID_STORED_DATA
