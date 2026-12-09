"""Business failures retain their meaning across direct and RPC calls."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from functools import partial

import pytest
from csp_sdk.backend import LifecycleChange
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.dispatch import INVALID_PARAMS, Dispatcher, RpcError
from csp_sdk.rpc.wire import ERROR_NAMES, encode_publication
from csp_sdk.testing import check_publication_profile, check_publication_validation
from helpers import URI, BackendSetup, revision_files, seed, store_tree

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub


@pytest.mark.parametrize(
    "method", ["stores/resolve", "crafts/publish", "crafts/update", "crafts/undeprecate", "crafts/revisions/unrevoke"]
)
@pytest.mark.parametrize(
    ("store", "reason"),
    [
        ("csp+https://other.example/alice/store", "backend_scope_mismatch"),
        ("csp+https://enterprise.example.com.evil/alice/store", "backend_scope_mismatch"),
        ("csp+https://enterprise.example.com/alice/store/extra", "invalid_store_uri"),
        ("csp+https://enterprise.example.com/ali_ce/store", "invalid_store_uri"),
        ("csp+https://enterprise.example.com/alice/%3Atore", "invalid_store_uri"),
    ],
)
def test_address_rejection_keeps_reason_without_host_access(method: str, store: str, reason: str) -> None:
    """Host-scope and malformed-address rejections remain distinct across RPC."""
    api = FakeGitHub()
    backend = BackendFactory().github(
        hosts=("enterprise.example.com",), apis={"enterprise.example.com": api}, cache_enabled=False
    )
    craft = f"{store}#{URI.id}"
    if method == "stores/resolve":
        params = {"store_uri": store}
    elif method in {"crafts/publish", "crafts/update"}:
        params = {"craft_uri": craft, **encode_publication(revision_files())}
        if method == "crafts/update":
            params["expected_index_digest"] = "sha256:" + "0" * 64
    else:
        pinned = method == "crafts/revisions/unrevoke"
        params = {
            "craft_uri": craft + "@sha256:" + "0" * 64 if pinned else craft,
            "expected_index_digest": "sha256:" + "0" * 64,
            "reason": "Review complete",
        }
    with pytest.raises(RpcError) as error:
        Dispatcher(backend).call(method, params)
    assert error.value.code == INVALID_PARAMS
    assert str(error.value) == "Invalid params"
    parameter = "/store_uri" if method == "stores/resolve" else "/craft_uri"
    assert error.value.data == {"reason": reason, "resource": {"kind": "store"}, "parameter": parameter}
    assert store not in str(error.value.data)
    assert api.calls == []


@pytest.mark.parametrize("method", ["stores/resolve", "crafts/fetch"])
@pytest.mark.parametrize(
    "path", ["alice/../store", "alice/%2e%2e/store", "alice//store", "alice/a%2fb", "alice/store/"]
)
def test_unsafe_store_paths_fail_at_the_rpc_boundary(method: str, path: str) -> None:
    """Path rejection precedes every API request, including repository lookup."""
    api = FakeGitHub()
    backend = BackendFactory().github(apis={"github.com": api}, cache_enabled=False)
    store = f"csp+https://github.com/{path}"
    parameter = "store_uri" if method == "stores/resolve" else "craft_uri"
    value = store if parameter == "store_uri" else f"{store}#{URI.id}"
    with pytest.raises(RpcError) as error:
        Dispatcher(backend).call(method, {parameter: value})
    assert error.value.code == INVALID_PARAMS
    assert error.value.data["reason"] == ("invalid_store_uri" if parameter == "store_uri" else "invalid_craft_uri")
    assert error.value.data["parameter"] == f"/{parameter}"
    assert api.calls == []


@pytest.mark.parametrize("transport", ["direct", "rpc"])
@pytest.mark.parametrize("operation", ["publish", "update"])
@pytest.mark.parametrize(
    ("store", "reason"),
    [
        ("csp+https://other.example/alice/store", "backend_scope_mismatch"),
        ("csp+https://enterprise.example.com/alice/store/extra", "invalid_store_uri"),
        ("csp+https://enterprise.example.com/ali_ce/store", "invalid_store_uri"),
    ],
)
def test_publication_destination_is_checked_before_source_reads(
    transport: str, operation: str, store: str, reason: str
) -> None:
    """Reject invalid destination addresses before fetching an accessible pinned source."""
    api = FakeGitHub()
    seed(api)
    source_store = StoreUri("csp+https://enterprise.example.com/alice/store")
    metadata = store_tree(api)[".csp_store/csp_store.json"]
    data = json.loads(api.blobs[metadata["sha"]])
    data["uri"] = str(source_store)
    raw = json.dumps(data).encode()
    metadata.update(sha=api.blob(raw), size=len(raw))
    backend = BackendFactory().github(
        hosts=("enterprise.example.com",), apis={"enterprise.example.com": api}, cache_enabled=False
    )
    files = revision_files()
    published = backend.operations.publish(CraftUri(source_store, URI.id), files)
    source = CraftUri(source_store, URI.id, published.revision)
    destination = CraftUri(StoreUri(store), URI.id)
    api.calls.clear()
    if transport == "direct":
        direct = (
            partial(backend.operations.publish, destination, files, source)
            if operation == "publish"
            else partial(backend.operations.update, destination, files, published.index.digest, source)
        )
        with pytest.raises(OperationError) as error:
            direct()
        assert error.value.reason == reason
        assert error.value.details.resource.kind == "store"
        assert not error.value.retryable
    else:
        params = {
            "craft_uri": str(destination),
            **encode_publication(files),
            "source_craft_uri": str(source),
        }
        if operation == "update":
            params["expected_index_digest"] = published.index.digest
        with pytest.raises(RpcError) as rpc_error:
            Dispatcher(backend).call("crafts/" + operation, params)
        assert rpc_error.value.code == INVALID_PARAMS
        assert rpc_error.value.data == {"reason": reason, "resource": {"kind": "store"}, "parameter": "/craft_uri"}
    assert api.calls == []


@pytest.mark.parametrize("transport", ["direct", "rpc"])
@pytest.mark.parametrize("failure", ["stale-index", "duplicate-id"])
def test_business_error_parity(setup_backend: BackendSetup, transport: str, failure: str) -> None:
    """Rejected operations leave the store unchanged and expose canonical error codes."""
    api, backend = setup_backend
    assert backend.operations.publish is not None
    assert backend.operations.update is not None
    assert backend.operations.deprecate is not None
    assert backend.operations.search is not None
    files = revision_files()
    published = backend.operations.publish(URI, files)
    if failure == "duplicate-id":
        other = revision_files("other-name")
        method = "crafts/publish"
        params = {"craft_uri": str(URI), **encode_publication(other)}
        direct = partial(backend.operations.publish, URI, other)
        expected = "AlreadyExists"
    else:
        backend.operations.deprecate(URI, LifecycleChange("Review"), published.index.digest)
        replacement = revision_files("replacement", prior=files)
        method = "crafts/update"
        params = {
            "craft_uri": str(URI),
            **encode_publication(replacement),
            "expected_index_digest": published.index.digest,
        }
        direct = partial(backend.operations.update, URI, replacement, published.index.digest)
        expected = "PreconditionFailed"
    head = api.repos["alice/store"]["head"]
    if transport == "direct":
        with pytest.raises(OperationError) as error:
            direct()
        assert error.value.code == expected
    else:
        with pytest.raises(RpcError) as rpc_error:
            Dispatcher(backend).call(method, params)
        assert ERROR_NAMES[rpc_error.value.code] == expected
    assert api.repos["alice/store"]["head"] == head


def test_publication_validation_parity(setup_backend: BackendSetup) -> None:
    """Run the shared corruption and history rejection cases through direct and RPC calls."""
    api, backend = setup_backend
    original = revision_files()
    replacement = revision_files("replacement", prior=original)
    first = check_publication_profile(backend, URI, original, replacement)

    @contextmanager
    def corrupt(failure: str) -> Iterator[None]:
        tree = store_tree(api)
        previous = deepcopy(tree)
        head = api.repos["alice/store"]["head"]
        if failure == "revision":
            tree.pop(f".csp_store/crafts/{URI.id}/revisions/{first.revision[7:]}/CRAFT.md")
        else:
            path = (
                ".csp_store/csp_store.json"
                if failure == "store_metadata"
                else f".csp_store/crafts/{URI.id}/craft_index.json"
            )
            tree[path].update(sha=api.blob(b"{"), size=1)
        try:
            yield
            assert api.repos["alice/store"]["head"] == head
        finally:
            tree.clear()
            tree.update(previous)

    check_publication_validation(
        backend,
        URI,
        replacement,
        revision_files("replacement"),
        corrupt=corrupt,
    )
