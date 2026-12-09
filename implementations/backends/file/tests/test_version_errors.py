"""Stored versions have the same classification through direct and RPC reads."""

import json
from pathlib import Path

import pytest
from csp_sdk.backend import SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from helpers import ID, bundle, seed, selected

from csp_backend_file.factory import BackendFactory

UNSUPPORTED_SPEC_VERSION = 1005


@pytest.mark.parametrize("method", ["stores/resolve", "crafts/fetch", "crafts/assets/fetch"])
def test_future_store_version(tmp_path: Path, method: str) -> None:
    """A newer store is unsupported, rather than corrupt, on every read route."""
    store = seed(tmp_path, bundle())
    path = tmp_path / ".csp_store/csp_store.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "csp_spec": "1.0.0"}))
    backend = BackendFactory().file(roots=(tmp_path,))
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(CraftUri(store, ID))
    assert error.value.code == "UnsupportedSpecVersion"
    params = {"store_uri": str(store)} if method == "stores/resolve" else {"craft_uri": f"{store}#{ID}"}
    if method == "crafts/assets/fetch":
        params.update({"craft_uri": f"{store}#{ID}@{selected(bundle())}", "path": "references/notes.md"})
    with pytest.raises(RpcError) as rpc:
        Dispatcher(backend).call(method, params)
    assert rpc.value.code == UNSUPPORTED_SPEC_VERSION


def test_unsupported_store_is_unavailable_in_search(tmp_path: Path) -> None:
    """Search isolates a store that requires another data-model implementation."""
    store = seed(tmp_path, bundle())
    path = tmp_path / ".csp_store/csp_store.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "csp_spec": "1.0.0"}))
    backend = BackendFactory().file(roots=(tmp_path,))
    result = backend.operations.search(SearchRequest(stores=(store,)))
    assert result.hits == ()
    assert len(result.errors) == 1
    assert result.errors[0].code == "Unavailable"


def test_unsupported_submitted_manifest_is_invalid_submission(tmp_path: Path) -> None:
    """A caller's future format is a submission failure with no committed change."""
    store = seed(tmp_path)
    files = bundle()
    manifest = files.get("craft_manifest.json")
    raw = json.dumps({**json.loads(manifest.content), "csp_spec": "1.0.0"}).encode()
    submitted = RevisionFiles(
        tuple(File(file.path, raw if file is manifest else file.content, file.executable) for file in files.files)
    )
    backend = BackendFactory().file(roots=(tmp_path,), user_uri="example.com/alice")
    with pytest.raises(OperationError) as error:
        backend.operations.publish(CraftUri(store, ID), submitted)
    assert error.value.code == "InvalidSubmission"
    assert error.value.reason == "unsupported_spec_version"
    assert not error.value.retryable
