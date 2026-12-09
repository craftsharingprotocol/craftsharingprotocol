"""The Git adapter preserves unsupported stored versions across RPC reads."""

import json

import pytest
from csp_sdk.errors import OperationError
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from helpers import URI, BackendSetup, store_tree

UNSUPPORTED_SPEC_VERSION = 1005


@pytest.mark.parametrize("method", ["stores/resolve", "crafts/fetch", "crafts/assets/fetch"])
def test_future_store_version(setup_backend: BackendSetup, method: str) -> None:
    """Current metadata gates every operation before any Craft can be returned."""
    api, backend = setup_backend
    entry = store_tree(api)[".csp_store/csp_store.json"]
    raw = json.dumps({**json.loads(api.blobs[entry["sha"]]), "csp_spec": "1.0.0"}).encode()
    entry.update(sha=api.blob(raw), size=len(raw))
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(URI)
    assert error.value.code == "UnsupportedSpecVersion"
    params = {"store_uri": str(URI.store)} if method == "stores/resolve" else {"craft_uri": str(URI)}
    if method == "crafts/assets/fetch":
        params.update({"craft_uri": str(URI) + "@sha256:" + "0" * 64, "path": "references/notes.md"})
    with pytest.raises(RpcError) as rpc:
        Dispatcher(backend).call(method, params)
    assert rpc.value.code == UNSUPPORTED_SPEC_VERSION
