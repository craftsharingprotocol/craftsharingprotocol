"""Independent optional operations across backend discovery and verified clients."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import LATER, BackendStub, RpcResolution, RpcRetrieval
from helpers import RPC_URI as URI

from csp_sdk.backend import (
    BackendOperations,
    LifecycleClear,
    MutationResult,
    UriPrefixAddressing,
)
from csp_sdk.client import Client, MemoryIndexState, StdioRegistration, connect_stdio, stdio
from csp_sdk.client.transport import StdioSession
from csp_sdk.model import CraftUri, encode_index
from csp_sdk.rpc.dispatch import Dispatcher


@pytest.mark.parametrize(
    "capability",
    [
        ("publisher", "publish", ("crafts/publish",)),
        ("updater", "update", ("crafts/update",)),
        ("deprecator", "deprecate", ("crafts/deprecate", "crafts/undeprecate")),
        ("revoker", "revoke", ("crafts/revisions/revoke", "crafts/revisions/unrevoke")),
    ],
)
def test_single_operation_is_discovered_and_callable(
    capability: tuple[str, str, tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each backend capability exposes its wire methods independently."""
    field, operation, methods = capability
    operations = BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve)
    fetched = operations.fetch(URI)
    uri = CraftUri(URI.store, URI.id, fetched.index.default_revision_digest) if field == "revoker" else URI
    index = encode_index({**fetched.index.document(), "updated_at": LATER}, URI.store)
    handlers = Mock(spec=BackendOperations)
    getattr(handlers, operation).return_value = MutationResult(uri, index.default_revision_digest, index)
    backend = replace(operations, **{operation: getattr(handlers, operation)})
    dispatcher = Dispatcher(BackendStub(operations=backend, addressing=UriPrefixAddressing("csp+demo://")))
    assert set(dispatcher.methods) == {
        "rpc.discover",
        "stores/resolve",
        "crafts/fetch",
        "crafts/assets/fetch",
        *methods,
    }
    registration = StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=("example-backend",))
    session = Mock(spec=StdioSession)
    session.registration = registration
    session.request.side_effect = lambda name, params, **_kwargs: dispatcher.call(name, params)
    session.request_batch.side_effect = lambda name, params: [dispatcher.call(name, item) for item in params]
    monkeypatch.setattr(stdio, "StdioSession", Mock(return_value=session))
    args: tuple = (uri, LifecycleClear("Review complete"), fetched.index.digest)
    if operation in {"publish", "update"}:
        args = (uri, fetched.files)
        if operation == "update":
            args += (fetched.index.digest,)
    direct = Client(BackendStub(backend, addressing=UriPrefixAddressing("csp+demo://")), MemoryIndexState())
    assert getattr(getattr(direct, field), operation)(*args).index == index
    observed = MemoryIndexState()
    accept = Mock(wraps=observed.accept)
    monkeypatch.setattr(observed, "accept", accept)
    with connect_stdio({"demo": registration}, observed) as client:
        for other in {"publisher", "updater", "deprecator", "revoker"} - {field}:
            assert getattr(client, other) is None
        assert getattr(getattr(client, field), operation)(*args).index == index
    assert session.request.call_args.args[0] == methods[-1]
    session.close.assert_called_once()
    accept.assert_called_once_with(URI.store, index)
