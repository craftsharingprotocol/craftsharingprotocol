"""Git tree faults rejected before revision materialization."""

import pytest
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from helpers import (
    ID,
    URI,
    BackendSetup,
    revision_files,
    store_tree,
)


class TestRetrievalRejection:
    """Complete retrieval rejects individual storage faults."""

    @pytest.mark.parametrize("mode", ["120000", "160000"], ids=["symlink", "submodule"])
    def test_fetch_rejects_non_regular_file(self, setup_backend: BackendSetup, mode: str) -> None:
        """Reject non-regular payloads before downloading their bodies."""
        api, backend = setup_backend
        first = backend.operations.publish(URI, revision_files())
        tree = store_tree(api)
        prefix = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/"
        path = prefix + "CRAFT.md"
        tree[path].update(mode=mode, type="commit" if mode == "160000" else "blob")
        api.calls.clear()

        with pytest.raises(OperationError) as error:
            backend.operations.fetch(URI)

        assert error.value.code == "InvalidStoredData"
        assert error.value.public_data() == {
            "reason": "invalid_data",
            "resource": {"kind": "craft_metadata", "path": "CRAFT.md"},
        }
        assert isinstance(error.value.__cause__, InvalidDataError)
        assert error.value.__cause__.path == path
        assert not any(endpoint.endswith("/git/blobs/" + tree[path]["sha"]) for endpoint, _, _ in api.calls)

    def test_update_rejects_unlisted_file(self, setup_backend: BackendSetup) -> None:
        """Publication verifies the full stored membership before retaining a revision."""
        api, backend = setup_backend
        first = backend.operations.publish(URI, revision_files())
        second = backend.operations.update(URI, revision_files(prior=revision_files()), first.index.digest)
        tree = store_tree(api)
        prefix = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/"
        path = prefix + "CRAFT.md"
        tree[prefix + "extra"] = {**tree[path], "path": prefix + "extra"}
        assert backend.operations.fetch(URI).index == second.index

        with pytest.raises(OperationError) as error:
            backend.operations.update(URI, revision_files(), second.index.digest)

        assert error.value.code == "InvalidStoredData"
        assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "revision"}}
        assert isinstance(error.value.__cause__, InvalidDataError)
        assert error.value.__cause__.path == prefix

    def test_fetch_rejects_missing_file(self, setup_backend: BackendSetup) -> None:
        """Reject a revision missing one declared payload."""
        api, backend = setup_backend
        first = backend.operations.publish(URI, revision_files())
        tree = store_tree(api)
        prefix = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/"
        path = prefix + "CRAFT.md"
        tree.pop(path)

        with pytest.raises(OperationError) as error:
            backend.operations.fetch(URI)

        assert error.value.code == "InvalidStoredData"
        assert error.value.resource.kind == "craft_metadata"

    def test_fetch_rejects_incorrect_size(self, setup_backend: BackendSetup) -> None:
        """Reject a declared size that differs from the manifest."""
        api, backend = setup_backend
        first = backend.operations.publish(URI, revision_files())
        tree = store_tree(api)
        prefix = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/"
        path = prefix + "CRAFT.md"
        tree[path]["size"] += 1
        api.calls.clear()

        with pytest.raises(OperationError) as error:
            backend.operations.fetch(URI)

        assert error.value.code == "InvalidStoredData"
        assert error.value.public_data() == {
            "reason": "invalid_data",
            "resource": {"kind": "craft_metadata", "path": "CRAFT.md"},
        }
        assert isinstance(error.value.__cause__, InvalidDataError)
        assert error.value.__cause__.path == path
        assert not any(endpoint.endswith("/git/blobs/" + tree[path]["sha"]) for endpoint, _, _ in api.calls)
