"""Store resolution preserves canonical metadata, visibility, and current access."""

import json
from unittest.mock import Mock

import pytest
from csp_sdk.backend import ResolveResult, SearchQuery, SearchRequest
from csp_sdk.client import StdioRegistration
from csp_sdk.client.stdio import RpcRetrieval
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri
from csp_sdk.rpc.dispatch import Dispatcher
from helpers import OTHER_ID, STORE, URI, BackendSetup, revision_files, store_tree

from csp_backend_github.addressing import GitHubAddressing


class TestResolutionAcceptance:
    """Canonical store metadata independent of published Craft state."""

    def test_rpc_fetch_ignores_unrelated_craft_metadata(self, setup_backend: BackendSetup) -> None:
        """A store lookup does not require catalog metadata from unrelated Crafts."""
        api, backend = setup_backend
        files = revision_files()
        healthy = backend.operations.publish(URI, files)
        other = backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other-helper", OTHER_ID))
        path = f".csp_store/crafts/{OTHER_ID}/revisions/{other.revision[7:]}/CRAFT.md"
        entry = store_tree(api)[path]
        entry["sha"] = api.blob(b"x" * entry["size"])
        session = Mock(
            spec=StdioSession,
            registration=StdioRegistration(addressing=GitHubAddressing(), command=("test-backend",)),
        )
        session.request.side_effect = Dispatcher(backend).call
        session.request_batch.side_effect = lambda method, params: [
            Dispatcher(backend).call(method, item) for item in params
        ]

        result = RpcRetrieval(session).fetch(URI)

        assert result.index == healthy.index
        assert {file.path: file for file in result.files.files} == {file.path: file for file in files.files}
        search = backend.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("Bound"), target="content"))
        assert search.hits == ()
        assert search.errors[0].code == "InvalidStoredData"

    def test_empty_store(self, setup_backend: BackendSetup) -> None:
        """Return exact canonical metadata bytes and enforced visibility."""
        api, backend = setup_backend

        result = backend.operations.resolve(STORE)

        assert isinstance(result, ResolveResult)
        blob = store_tree(api)[".csp_store/csp_store.json"]["sha"]
        assert result.store_metadata == api.blobs[blob]
        assert result.store_audience.scope == "personal"
        assert [(endpoint, method) for endpoint, method, _ in api.calls] == [("graphql", "POST")] * 2

    def test_repeated_resolution_returns_complete_summary(self, setup_backend: BackendSetup) -> None:
        """Repeated reads return the complete store metadata and visibility."""
        _, backend = setup_backend
        first = backend.operations.resolve(STORE)

        result = backend.operations.resolve(STORE)

        assert result == first
        assert isinstance(result, ResolveResult)

    @pytest.mark.parametrize("change", ["metadata", "visibility"])
    def test_resolution_reflects_current_view(self, setup_backend: BackendSetup, change: str) -> None:
        """Each lookup observes the current store metadata and visibility."""
        api, backend = setup_backend
        first = backend.operations.resolve(STORE)
        metadata = first.store_metadata
        if change == "visibility":
            api.repos["alice/store"]["visibility"] = "public"
        else:
            data = json.loads(metadata)
            data["description"] = "Other metadata"
            metadata = json.dumps(data).encode()
            store_tree(api)[".csp_store/csp_store.json"].update(sha=api.blob(metadata), size=len(metadata))

        result = backend.operations.resolve(STORE)

        assert isinstance(result, ResolveResult)
        assert result.store_metadata == metadata
        assert (
            result.store_audience.scope
            == {"private": "personal", "public": "public"}[api.repos["alice/store"]["visibility"]]
        )


class TestResolutionRejection:
    """Requests cannot bypass current access or metadata validation."""

    def test_repeated_resolution_rechecks_access(self, setup_backend: BackendSetup) -> None:
        """Reject a previously readable store after access is lost."""
        api, backend = setup_backend
        backend.operations.resolve(STORE)
        api.repos["alice/store"]["read"] = False

        with pytest.raises(OperationError):
            backend.operations.resolve(STORE)

    @pytest.mark.parametrize("fault", ["missing", "json", "identity", "version", "symlink", "executable", "size"])
    def test_invalid_store_metadata(self, setup_backend: BackendSetup, fault: str) -> None:
        """Direct resolution preserves canonical metadata and regular-file requirements."""
        api, backend = setup_backend
        tree = store_tree(api)
        path = ".csp_store/csp_store.json"
        entry = tree[path]
        if fault == "missing":
            del tree[path]
        elif fault in {"symlink", "executable"}:
            entry["mode"] = "120000" if fault == "symlink" else "100755"
        elif fault == "size":
            entry["size"] = 1_048_577
        else:
            data = json.loads(api.blobs[entry["sha"]])
            if fault == "identity":
                data["uri"] = "csp+https://github.com/alice/other"
            elif fault == "version":
                data["csp_spec"] = "99.0.0"
            raw = b"{" if fault == "json" else json.dumps(data).encode()
            entry.update(sha=api.blob(raw), size=len(raw))

        with pytest.raises(OperationError) as failure:
            backend.operations.resolve(STORE)

        assert failure.value.code == ("UnsupportedSpecVersion" if fault == "version" else "InvalidStoredData")
        assert failure.value.resource.kind == "store"
        assert len(api.calls) == 1


@pytest.mark.parametrize("truncated", [False, True])
def test_resolution_pins_credentials(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, truncated: bool
) -> None:
    """An account switch cannot return metadata from the previous caller's request."""
    api, backend = setup_backend
    request = api.request

    def switch_account(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(endpoint, method, body)
        if endpoint == "graphql" and not (body or {}).get("query", "").startswith("query CspStoreAudience("):
            result["data"]["repository"]["defaultBranchRef"]["target"]["f0"]["object"]["isTruncated"] = truncated
            api.actor = "bob"
        return result

    monkeypatch.setattr(api, "request", switch_account)
    with pytest.raises(OperationError) as failure:
        backend.operations.resolve(STORE)
    assert failure.value.code == "Unauthenticated"
    assert failure.value.reason == "authentication_changed"


def test_truncated_resolution_reads_exact_blob(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Truncated GraphQL text uses complete bytes from the selected blob."""
    api, backend = setup_backend
    request = api.request

    def truncate(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(endpoint, method, body)
        if endpoint == "graphql" and not (body or {}).get("query", "").startswith("query CspStoreAudience("):
            blob = result["data"]["repository"]["defaultBranchRef"]["target"]["f0"]["object"]
            blob.update(isTruncated=True, text="{")
        return result

    monkeypatch.setattr(api, "request", truncate)
    result = backend.operations.resolve(STORE)
    blob = store_tree(api)[".csp_store/csp_store.json"]["sha"]
    assert result.store_metadata == api.blobs[blob]
    assert [endpoint for endpoint, _, _ in api.calls] == ["graphql", f"repos/alice/store/git/blobs/{blob}", "graphql"]
