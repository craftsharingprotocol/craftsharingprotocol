"""Exact store submissions, optional capabilities, and retryable RPC acknowledgement failures."""

import base64
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from fixtures.read_only_backend import URI, make_backend
from pydantic import ValidationError

from csp_sdk.backend import StaticBackend, StoreAudience, StoreCreateResult, UriPrefixAddressing
from csp_sdk.backend.store import store_submission
from csp_sdk.client import Client, MemoryIndexState, StdioRegistration, connect_stdio, stdio
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import InvalidParameterError, OperationError, PreconditionFailedError, TransportError
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc._results import decode_store_create
from csp_sdk.rpc.dispatch import INVALID_PARAMS, Dispatcher, dispatch_line
from csp_sdk.rpc.errors import INTERNAL_ERROR


def with_operations(**operations: object) -> StaticBackend:
    """Compose optional roles with the current fixture backend contract."""
    backend = make_backend()
    return StaticBackend(operations=replace(backend.operations, **operations), addressing=backend.addressing)


def inputs() -> tuple[bytes, dict]:
    """Use the independently authored demo store as a valid submission."""
    raw = make_backend().operations.resolve(URI.store).store_metadata
    return raw, {key: value for key, value in store_submission(URI.store, raw).items() if key != "uri"}


def test_stale_store_metadata_error_identifies_the_request_parameter() -> None:
    """The wire error identifies the failed guard and keeps backend diagnostics private."""
    _, metadata = inputs()
    backend = with_operations(
        update_store=Mock(
            side_effect=PreconditionFailedError("private backend details", parameter="/expected_metadata_digest")
        )
    )
    request = {
        "jsonrpc": "2.0",
        "id": 9,
        "method": "stores/update",
        "params": {
            "store_uri": str(URI.store),
            "metadata": metadata,
            "expected_metadata_digest": "sha256:" + "0" * 64,
        },
    }
    assert dispatch_line(Dispatcher(backend, strict=True), json.dumps(request).encode()) == {
        "jsonrpc": "2.0",
        "id": 9,
        "error": {
            "code": 1007,
            "message": "precondition-failed",
            "data": {"parameter": "/expected_metadata_digest"},
        },
    }


def test_creation_result_converts_between_python_fields_and_api_json() -> None:
    """Typed Python fields and API JSON round-trip through the public result."""
    raw, _ = inputs()
    document = {
        "store_uri": str(URI.store),
        "store_metadata_digest": store_metadata_digest(raw),
        "store_audience": {"scope": "personal"},
    }
    result = StoreCreateResult.model_validate_json(json.dumps(document))
    assert result.store_uri == URI.store
    assert result == StoreCreateResult(
        store_uri=URI.store,
        store_metadata_digest=store_metadata_digest(raw),
        store_audience=StoreAudience(scope="personal"),
    )
    assert result.model_dump(mode="json", by_alias=True) == document
    assert json.loads(result.model_dump_json(by_alias=True)) == document
    assert (
        decode_store_create(
            {
                "store": {
                    "uri": document["store_uri"],
                    "metadata_digest": document["store_metadata_digest"],
                    "audience": document["store_audience"],
                }
            }
        )
        == result
    )


@pytest.mark.parametrize(
    ("api_name", "legacy_name"), [("uri", "store_uri"), ("metadata_digest", "store_metadata_digest")]
)
def test_rpc_creation_result_requires_api_field_names(api_name: str, legacy_name: str) -> None:
    """Creation responses reject noncanonical field names."""
    raw, _ = inputs()
    store = {
        "uri": str(URI.store),
        "metadata_digest": store_metadata_digest(raw),
        "audience": {"scope": "personal"},
    }
    store[legacy_name] = store.pop(api_name)
    with pytest.raises(ValidationError):
        decode_store_create({"store": store})


def test_creation_result_rejects_nested_uri_objects() -> None:
    """JSON store URIs are strings rather than nested Python dataclass fields."""
    raw, _ = inputs()
    with pytest.raises(ValidationError):
        StoreCreateResult.model_validate(
            {
                "store_uri": {"value": str(URI.store)},
                "store_metadata_digest": store_metadata_digest(raw),
                "store_audience": {"scope": "personal"},
            }
        )


@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("transport", ["direct", "stdio"])
def test_optional_store_operations(operation: str, transport: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A single optional role works through direct and discovered SDK consumers."""
    raw, expected = inputs()
    role = Mock(
        return_value=StoreCreateResult(
            store_uri=URI.store,
            store_metadata_digest=store_metadata_digest(raw),
            store_audience=StoreAudience(scope="personal"),
        )
        if operation == "create"
        else store_metadata_digest(raw)
    )
    backend = with_operations(**{operation + "_store": role})
    dispatcher = Dispatcher(backend)
    assert "stores/" + operation in dispatcher.methods
    registration = StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=("trusted-backend",))
    session = Mock(spec=StdioSession)
    session.registration = registration
    session.request.side_effect = lambda name, params, **_kwargs: dispatcher.call(name, params)
    monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))

    def exercise(client: Client) -> None:
        target = getattr(client, "store_creator" if operation == "create" else "store_updater")
        assert client.store_resolver.resolve(URI.store).store_metadata == raw
        arguments = (
            URI.store,
            raw,
            StoreAudience(scope="personal") if operation == "create" else store_metadata_digest(raw),
        )
        result = getattr(target, operation)(*arguments)
        assert result == (
            StoreCreateResult(
                store_uri=URI.store,
                store_metadata_digest=store_metadata_digest(raw),
                store_audience=StoreAudience(scope="personal"),
            )
            if operation == "create"
            else store_metadata_digest(raw)
        )
        persisted = raw if transport == "direct" else dump({"csp_spec": "0.19.0", "uri": str(URI.store), **expected})
        role.assert_called_once_with(URI.store, persisted, arguments[2])
        if transport == "stdio":
            request = next(call for call in session.request.call_args_list if call.args[0] == "stores/" + operation)
            assert request.args[1]["metadata"] == expected
            assert "storeMetadataBase64" not in request.args[1]

    if transport == "direct":
        exercise(Client(backend, MemoryIndexState()))
    else:
        with connect_stdio({"demo": registration}, MemoryIndexState()) as client:
            exercise(client)


def test_absent_store_roles() -> None:
    """Unsupported store operations stay absent from discovery and the consumer."""
    backend = make_backend()
    client = Client(backend, MemoryIndexState())
    assert client.store_creator is None
    assert client.store_updater is None
    assert "stores/create" not in Dispatcher(backend).methods
    assert "stores/update" not in Dispatcher(backend).methods


@pytest.mark.parametrize("method", ["create", "update"])
def test_rpc_materializes_metadata_from_the_target_uri(method: str) -> None:
    """The request's target supplies the stored identity and binds its digest."""
    raw, fields = inputs()
    alias = StoreUri("csp+demo://EXAMPLE/STORE")

    def write(store: StoreUri, metadata: bytes, _condition: object) -> object:
        assert store == alias
        assert json.loads(metadata) == {**json.loads(raw), "uri": str(alias)}
        digest = store_metadata_digest(metadata)
        return (
            StoreCreateResult(
                store_uri=store, store_metadata_digest=digest, store_audience=StoreAudience(scope="personal")
            )
            if method == "create"
            else digest
        )

    role = Mock(side_effect=write)
    backend = with_operations(**{method + "_store": role})
    params = {"store_uri": str(alias), "metadata": fields}
    params.update(
        {"audience": {"scope": "personal"}}
        if method == "create"
        else {"expected_metadata_digest": store_metadata_digest(raw)}
    )
    result = Dispatcher(backend).call("stores/" + method, params)
    assert result["store"]["metadata_digest"] == store_metadata_digest(role.call_args.args[1])
    role.assert_called_once()


@pytest.mark.parametrize("transport", ["direct", "dispatcher", "stdio"])
@pytest.mark.parametrize("failure", ["uri", "digest", "audience", "legacy"])
def test_creation_acknowledgement_must_match_submission(
    transport: str, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mismatched committed state is a retryable failure across every consumer boundary."""
    raw, fields = inputs()
    result = StoreCreateResult(
        store_uri=URI.store,
        store_metadata_digest=store_metadata_digest(raw),
        store_audience=StoreAudience(scope="personal"),
    )
    changes = {
        "uri": {"store_uri": StoreUri("csp+demo://other/store")},
        "digest": {"store_metadata_digest": "sha256:" + "0" * 64},
        "audience": {"store_audience": StoreAudience(scope="public")},
    }
    result = URI.store if failure == "legacy" else result.model_copy(update=changes[failure])
    backend = with_operations(create_store=Mock(return_value=result))
    dispatcher = Dispatcher(backend)
    if transport == "dispatcher":
        response = dispatch_line(
            dispatcher,
            dump(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "stores/create",
                    "params": {
                        "store_uri": str(URI.store),
                        "metadata": fields,
                        "audience": {"scope": "personal"},
                    },
                }
            ),
        )
        assert (response["error"]["code"], set(response["error"]["data"])) == (INTERNAL_ERROR, {"diagnostic_id"})
        return
    if transport == "stdio":
        acknowledgement = (
            {"store": str(URI.store)}
            if failure == "legacy"
            else {
                "store": {
                    "uri": str(result.store_uri),
                    "metadata_digest": result.store_metadata_digest,
                    "audience": result.store_audience.model_dump(),
                }
            }
        )
        session = Mock(spec=StdioSession)
        session.registration = StdioRegistration(addressing=backend.addressing, command=("trusted-backend",))
        session.request.side_effect = lambda method, _params, **_kwargs: (
            dispatcher.discover() if method == "rpc.discover" else acknowledgement
        )
        monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))
        with (
            connect_stdio({"demo": session.registration}, MemoryIndexState()) as client,
            pytest.raises(TransportError),
        ):
            client.store_creator.create(URI.store, raw, StoreAudience(scope="personal"))
        assert session.close.called
    else:
        with pytest.raises(TransportError):
            Client(backend, MemoryIndexState()).store_creator.create(URI.store, raw, StoreAudience(scope="personal"))


@pytest.mark.parametrize("operation", ["create", "update", "resolve"])
def test_store_clients_enforce_registered_scope(operation: str) -> None:
    """Direct clients reject other address families before calling storage."""
    callback = Mock()
    field = operation if operation == "resolve" else operation + "_store"
    client = Client(with_operations(**{field: callback}), MemoryIndexState())
    target = getattr(
        client, {"create": "store_creator", "update": "store_updater", "resolve": "store_resolver"}[operation]
    )
    raw, _ = inputs()
    arguments = (
        ()
        if operation == "resolve"
        else (raw, StoreAudience(scope="personal") if operation == "create" else store_metadata_digest(raw))
    )
    with pytest.raises(OperationError) as error:
        getattr(target, operation)(StoreUri("csp+other://example/store"), *arguments)
    assert error.value.code == "UnsupportedScheme"
    callback.assert_not_called()


@pytest.mark.parametrize("transport", ["direct", "rpc", "stdio"])
def test_store_administration_preserves_backend_identity(transport: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Backend address rules govern metadata and acknowledgement identity."""
    raw, _ = inputs()
    alias = StoreUri("csp+demo://EXAMPLE/STORE")
    alias_metadata = dump({**json.loads(raw), "uri": str(alias)})
    backend = replace(
        with_operations(
            create_store=Mock(
                side_effect=lambda _store, _metadata, audience: StoreCreateResult(
                    store_uri=URI.store, store_metadata_digest=store_metadata_digest(raw), store_audience=audience
                )
            ),
            update_store=Mock(return_value=store_metadata_digest(raw)),
            resolve=Mock(return_value=make_backend().operations.resolve(URI.store)),
        ),
        addressing=UriPrefixAddressing("csp+demo://", store_identity=lambda store: StoreUri(str(store).lower())),
    )
    if transport == "direct":
        client = Client(backend, MemoryIndexState())
        assert client.store_creator.create(alias, alias_metadata, StoreAudience(scope="personal")) == StoreCreateResult(
            store_uri=URI.store,
            store_metadata_digest=store_metadata_digest(raw),
            store_audience=StoreAudience(scope="personal"),
        )
        assert client.store_updater.update(alias, raw, store_metadata_digest(raw)) == store_metadata_digest(raw)
        assert client.store_resolver.resolve(alias).store_metadata == raw
    elif transport == "rpc":
        dispatcher = Dispatcher(backend)
        params = {"store_uri": str(URI.store), "metadata": inputs()[1]}
        assert dispatcher.call("stores/create", {**params, "audience": {"scope": "personal"}}) == {
            "store": {
                "uri": str(URI.store),
                "metadata_digest": store_metadata_digest(raw),
                "audience": {"scope": "personal"},
            }
        }
        assert dispatcher.call("stores/update", {**params, "expected_metadata_digest": store_metadata_digest(raw)}) == {
            "store": {"metadata_digest": store_metadata_digest(raw)}
        }
    else:
        session = Mock(spec=StdioSession)
        session.registration = StdioRegistration(addressing=backend.addressing, command=("trusted-backend",))
        dispatcher = Dispatcher(backend)
        session.request.side_effect = lambda method, params, **_kwargs: dispatcher.call(method, params)
        monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))
        with connect_stdio({"demo": session.registration}, MemoryIndexState()) as client:
            assert client.store_creator.create(
                alias, alias_metadata, StoreAudience(scope="personal")
            ) == StoreCreateResult(
                store_uri=URI.store,
                store_metadata_digest=store_metadata_digest(raw),
                store_audience=StoreAudience(scope="personal"),
            )
            assert client.store_updater.update(alias, raw, store_metadata_digest(raw)) == store_metadata_digest(raw)


@pytest.mark.parametrize("transport", ["direct", "dispatcher", "stdio"])
def test_invalid_created_address_is_retryable(transport: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Address-policy rejection after a write cannot imply that nothing was applied."""
    invalid = StoreUri("csp+demo://invalid/store")

    def identity(store: StoreUri) -> StoreUri:
        if store == invalid:
            raise InvalidParameterError("invalid backend address")
        return store

    addressing = UriPrefixAddressing("csp+demo://", store_identity=identity)
    backend = replace(
        with_operations(
            create_store=Mock(
                return_value=StoreCreateResult(
                    store_uri=invalid,
                    store_metadata_digest=store_metadata_digest(inputs()[0]),
                    store_audience=StoreAudience(scope="personal"),
                )
            )
        ),
        addressing=addressing,
    )
    raw, _ = inputs()
    if transport == "dispatcher":
        response = dispatch_line(
            Dispatcher(backend),
            dump(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "stores/create",
                    "params": {
                        "store_uri": str(URI.store),
                        "metadata": inputs()[1],
                        "audience": {"scope": "personal"},
                    },
                }
            ),
        )
        assert (response["error"]["code"], set(response["error"]["data"])) == (INTERNAL_ERROR, {"diagnostic_id"})
        return
    if transport == "stdio":
        session = Mock(spec=StdioSession)
        session.registration = StdioRegistration(addressing=addressing, command=("trusted-backend",))
        session.request.side_effect = lambda method, _params, **_kwargs: (
            Dispatcher(backend).discover()
            if method == "rpc.discover"
            else {
                "store": {
                    "uri": str(invalid),
                    "metadata_digest": store_metadata_digest(raw),
                    "audience": {"scope": "personal"},
                }
            }
        )
        monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))
        with (
            connect_stdio({"demo": session.registration}, MemoryIndexState()) as client,
            pytest.raises(TransportError),
        ):
            client.store_creator.create(URI.store, raw, StoreAudience(scope="personal"))
        assert session.close.called
    else:
        with pytest.raises(TransportError):
            Client(backend, MemoryIndexState()).store_creator.create(URI.store, raw, StoreAudience(scope="personal"))


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"uri": "csp+demo://other/store"}, "InvalidSubmission"),
        ({"csp_spec": "0.2.0"}, "InvalidSubmission"),
        ({"extra": "value"}, "InvalidSubmission"),
    ],
)
def test_invalid_metadata_never_mutates(change: dict, code: str) -> None:
    """Validate identity, version, and metadata fields before a backend call."""
    raw, _ = inputs()
    raw = dump({**json.loads(raw), **change})
    create = Mock()
    client = Client(with_operations(create_store=create), MemoryIndexState())
    with pytest.raises(OperationError) as error:
        client.store_creator.create(URI.store, raw, StoreAudience(scope="personal"))
    assert error.value.code == code
    assert not error.value.retryable
    create.assert_not_called()


@pytest.mark.parametrize("expected", [{}, None, 7, "", "sha256:abc", "sha256:" + "A" * 64, "sha256:" + "0" * 64 + "\n"])
def test_invalid_reviewed_metadata_never_mutates(expected: object) -> None:
    """Reject malformed preconditions before invoking any backend mutation."""
    update = Mock()
    client = Client(with_operations(update_store=update), MemoryIndexState())
    with pytest.raises(OperationError):
        client.store_updater.update(URI.store, inputs()[0], expected)
    update.assert_not_called()


@pytest.mark.parametrize("operation", ["create", "update"])
def test_invalid_acknowledgement_is_retryable(operation: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid post-write responses close the connection and are never retried automatically."""
    dispatcher = Dispatcher(with_operations(create_store=Mock(), update_store=Mock()))
    session = Mock(spec=StdioSession)
    registration = StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=("trusted-backend",))
    session.registration = registration
    session.request.side_effect = lambda name, _params, **_kwargs: (
        dispatcher.call(name, _params) if name in {"rpc.discover", "stores/resolve"} else {"unexpected": True}
    )
    monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))
    raw, _ = inputs()
    with connect_stdio({"demo": registration}, MemoryIndexState()) as client:
        target = client.store_creator if operation == "create" else client.store_updater
        with pytest.raises(OperationError) as error:
            getattr(target, operation)(
                URI.store, raw, StoreAudience(scope="personal") if operation == "create" else store_metadata_digest(raw)
            )
    assert error.value.code == "TransportError"
    assert error.value.retryable
    assert session.close.called


@pytest.mark.parametrize("method", ["create", "update"])
def test_rpc_request_shapes_and_scope(method: str) -> None:
    """Reject encoded metadata, incomplete objects, extra fields, and mismatched schemes."""
    raw, expected = inputs()
    role = Mock()
    backend = with_operations(**{method + "_store": role})
    dispatcher = Dispatcher(backend)
    params = {"store_uri": str(URI.store), "metadata": expected}
    params.update(
        {"audience": {"scope": "personal"}}
        if method == "create"
        else {"expected_metadata_digest": store_metadata_digest(raw)}
    )
    invalid_values = [
        {"storeMetadataBase64": base64.b64encode(raw).decode()},
        {"store_metadata": expected},
        {"metadata": base64.b64encode(raw).decode()},
        {"metadata": json.dumps(expected)},
        {"metadata": None},
        {"metadata": []},
        {"metadata": {}},
        {"metadata": {**expected, "csp_spec": "0.19.0"}},
        {"metadata": {**expected, "uri": str(URI.store)}},
        {"extra": True},
        {"store_uri": "csp+other://example/store"},
    ]
    if method == "update":
        invalid_values.extend(
            [
                {"expectedStoreMetadata": expected},
                {"expected_metadata_digest": expected},
                {"expected_metadata_digest": "sha256:abc"},
            ]
        )
    for invalid in invalid_values:
        response = dispatch_line(
            dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "stores/" + method, "params": {**params, **invalid}})
        )
        assert response["error"]["code"] == INVALID_PARAMS
    role.assert_not_called()


def test_metadata_digest_preserves_values_and_ignores_document_formatting() -> None:
    """Match a fixed canonical digest while retaining Unicode, nulls, identity, and array order."""
    document = {
        "uri": "csp+https://github.com/example/private-store",
        "name": "private-store",
        "description": "Private development store",
        "guidelines": "Reviewed content only",
        "tags": [],
        "curator": {"uri": "github.com/example"},
    }
    expected = "sha256:2abc5826f92b5ab65864c9a104cccdcafe2919f1cc2c35d2e3818d8e62c508b4"
    assert store_metadata_digest(dump(document)) == expected
    formatted = json.dumps({"csp_spec": "0.19.0", **dict(reversed(list(document.items())))}, indent=4).encode()
    assert store_metadata_digest(formatted) == expected
    document["description"] = "Updated private development store"
    assert (
        store_metadata_digest(dump(document))
        == "sha256:fc98fbde0353467fd437bb2c181393037f31d1e1402f43c6ace8cdcf6fbc92fa"
    )
    document["description"] = "Café 🐈\n\t\u000f"
    assert store_metadata_digest(json.dumps(document, ensure_ascii=True).encode()) == store_metadata_digest(
        dump(document)
    )
    for changed in [
        {"uri": "csp+https://github.com/example/clone"},
        {"description": "Café 🐈\n\t\u000f"},
        {"curator": {"uri": "github.com/example", "name": None}},
        {"tags": ["first", "second"]},
    ]:
        assert store_metadata_digest(dump({**document, **changed})) != store_metadata_digest(dump(document))
    assert store_metadata_digest(dump({**document, "tags": ["first", "second"]})) != store_metadata_digest(
        dump({**document, "tags": ["second", "first"]})
    )


def test_invalid_unicode_metadata_never_mutates() -> None:
    """Canonical JSON cannot represent a lone Unicode surrogate."""
    raw, _ = inputs()
    invalid = json.dumps({**json.loads(raw), "description": "\ud800"}).encode()
    update = Mock()
    client = Client(with_operations(update_store=update), MemoryIndexState())
    with pytest.raises(OperationError) as error:
        client.store_updater.update(URI.store, invalid, store_metadata_digest(raw))
    assert error.value.code == "InvalidSubmission"
    assert not error.value.retryable
    update.assert_not_called()


@pytest.mark.parametrize("transport", ["direct", "dispatcher", "stdio"])
def test_mismatched_metadata_digest_acknowledgement_is_retryable(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A syntactically valid digest for other metadata cannot acknowledge the submitted update."""
    raw, _ = inputs()
    backend = with_operations(update_store=Mock(return_value="sha256:" + "0" * 64))
    dispatcher = Dispatcher(backend)
    if transport == "dispatcher":
        result = dispatch_line(
            dispatcher,
            dump(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "stores/update",
                    "params": {
                        "store_uri": str(URI.store),
                        "metadata": inputs()[1],
                        "expected_metadata_digest": store_metadata_digest(raw),
                    },
                }
            ),
        )
        assert (result["error"]["code"], set(result["error"]["data"])) == (INTERNAL_ERROR, {"diagnostic_id"})
        return
    if transport == "stdio":
        session = Mock(spec=StdioSession)
        session.registration = StdioRegistration(addressing=backend.addressing, command=("trusted-backend",))
        session.request.side_effect = lambda name, _params, **_kwargs: (
            dispatcher.call(name, _params)
            if name in {"rpc.discover", "stores/resolve"}
            else {"store": {"metadata_digest": "sha256:" + "0" * 64}}
        )
        monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))
        with (
            connect_stdio({"demo": session.registration}, MemoryIndexState()) as client,
            pytest.raises(TransportError),
        ):
            client.store_updater.update(URI.store, raw, store_metadata_digest(raw))
        assert session.close.called
    else:
        with pytest.raises(TransportError):
            Client(backend, MemoryIndexState()).store_updater.update(URI.store, raw, store_metadata_digest(raw))
