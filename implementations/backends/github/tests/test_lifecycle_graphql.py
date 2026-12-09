"""Targeted lifecycle reads and conditional GraphQL commit failure boundaries."""

import json
import subprocess

import pytest
from csp_sdk.backend import LifecycleChange
from csp_sdk.errors import OperationError
from helpers import ACTOR, URI, BackendSetup, revision_files, store_tree

from csp_backend_github.api import GhApi


@pytest.mark.parametrize("fault", ["wrong-path", "denied", "non-null", "missing-alias"])
def test_lifecycle_absence_does_not_hide_other_query_errors(setup_backend: BackendSetup, fault: str) -> None:
    """Only a file-scoped NOT_FOUND with an explicit null field represents absence."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    store_tree(api).pop(".csp_store/crafts_catalog.json")
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "graphql" and "f0:file" in body["query"]:
            target = response["data"]["repository"]["defaultBranchRef"]["target"]
            error = response["errors"][0]
            if fault == "wrong-path":
                error["path"] = ["repository"]
            elif fault == "denied":
                error["type"] = "FORBIDDEN"
            elif fault == "non-null":
                target["f2"] = {}
            else:
                del target["f2"]
        return response

    api.request = request
    before = api.repos["alice/store"]["head"]
    with pytest.raises(OperationError) as error:
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    assert error.value.code == ("PermissionDenied" if fault == "denied" else "NotFound")
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before


@pytest.mark.parametrize("fault", ["truncated", "mode", "size", "hash", "binary", "missing", "object"])
def test_lifecycle_rejects_invalid_inline_index(setup_backend: BackendSetup, fault: str) -> None:
    """An incomplete or altered inline blob cannot satisfy the reviewed precondition."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "graphql" and "f0:file" in body["query"]:
            target = response["data"]["repository"]["defaultBranchRef"]["target"]
            item = target["f1"]
            if fault == "truncated":
                item["object"]["isTruncated"] = True
            elif fault == "mode":
                item["mode"] = 0o120000
            elif fault == "size":
                item["size"] += 1
            elif fault == "hash":
                item["oid"] = "0" * 40
            elif fault == "binary":
                item["object"]["text"] = None
            elif fault == "object":
                item["object"] = None
            else:
                del target["f1"]
        return response

    api.request = request
    before = api.repos["alice/store"]["head"]
    with pytest.raises(OperationError) as error:
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    assert error.value.code == "InvalidStoredData"
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before


@pytest.mark.parametrize("fault", ["missing", "parent", "ref", "partial-error", "unscoped-error"])
def test_lifecycle_invalid_acknowledgement_is_not_retried(setup_backend: BackendSetup, fault: str) -> None:
    """A committed mutation with an invalid response is retryable, and the resend commits nothing."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    original = api.request
    mutations = 0

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        nonlocal mutations
        response = original(endpoint, method, body)
        if endpoint == "graphql" and body["query"].startswith("mutation"):
            mutations += 1
            payload = response["data"]["createCommitOnBranch"]
            if fault == "missing":
                response["data"] = []
            elif fault == "parent":
                payload["commit"]["parents"]["nodes"] = []
            elif fault == "ref":
                payload["ref"]["target"]["oid"] = first.revision
            elif fault == "partial-error":
                response["errors"] = [{"type": "STALE_DATA", "path": ["createCommitOnBranch"]}]
            else:
                response["data"] = None
                response["errors"] = [{"type": "STALE_DATA"}]
        return response

    api.request = request
    with pytest.raises(OperationError) as error:
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert mutations == 1
    current = backend.operations.fetch(URI).index
    assert current.deprecated.reason == "Retired"
    head = api.repos["alice/store"]["head"]
    assert backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest).index == current
    assert mutations == 1
    assert api.repos["alice/store"]["head"] == head


@pytest.mark.parametrize("change", ["actor", "visibility", "branch", "access"])
def test_lifecycle_binds_initial_state_and_enforces_write_access(setup_backend: BackendSetup, change: str) -> None:
    """One read binds identity and branch; GitHub enforces access at commit time."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    original = api.request
    graphql_calls = 0
    before = api.repos["alice/store"]["head"]

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        nonlocal graphql_calls
        if endpoint == "graphql" and body["query"].startswith("mutation"):
            value = body["variables"]["input"]
            assert value["branch"] == {"repositoryNameWithOwner": "alice/store", "branchName": "main"}
            assert value["expectedHeadOid"] == before
            assert api.actor == "alice"
        response = original(endpoint, method, body)
        if endpoint == "graphql":
            graphql_calls += 1
            if "f0:file" in body["query"]:
                repo = api.repos["alice/store"]
                if change == "actor":
                    api.actor = "bob"
                elif change == "visibility":
                    repo["visibility"] = "public"
                elif change == "branch":
                    repo["default_branch"] = "release"
                else:
                    repo["write"] = False
        return response

    api.request = request
    if change == "access":
        with pytest.raises(OperationError) as error:
            backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
        assert error.value.code == "PermissionDenied"
        assert not error.value.retryable
        assert api.repos["alice/store"]["head"] == before
    else:
        result = backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
        assert result.index.deprecated.by == ACTOR
        assert api.repos["alice/store"]["head"] != before
        assert api.actor == ("bob" if change == "actor" else "alice")
    expected_calls = 2
    assert graphql_calls == expected_calls


def test_missing_graphql_cannot_stage_a_lifecycle_write(setup_backend: BackendSetup) -> None:
    """A failed required snapshot query leaves the published index unchanged."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    before = api.repos["alice/store"]["head"]
    api.graphql_supported = False
    api.calls.clear()
    with pytest.raises(OperationError) as error:
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_lifecycle_rebuilds_catalog_in_same_commit(setup_backend: BackendSetup) -> None:
    """The authoritative lifecycle index and rebuilt catalog are committed together."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    path = ".csp_store/crafts_catalog.json"
    raw = b'{"stale":true}'
    store_tree(api)[path] = {"path": path, "sha": api.blob(raw), "size": len(raw), "mode": "100644", "type": "blob"}
    backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    assert json.loads(api.files("alice/store")[path])["crafts"][URI.id]["deprecated"]["reason"] == "Retired"
    assert backend.operations.fetch(URI).index.deprecated.reason == "Retired"


@pytest.mark.parametrize("error_type", ["FORBIDDEN", "NOT_FOUND", "UNPROCESSABLE"])
def test_lifecycle_confirmed_rejection_is_not_retried(setup_backend: BackendSetup, error_type: str) -> None:
    """A scoped resolver rejection confirms no commit without authorizing a retry."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    original = api.request
    mutations = 0

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        nonlocal mutations
        if endpoint == "graphql" and body["query"].startswith("mutation"):
            mutations += 1
            return {
                "data": {"createCommitOnBranch": None},
                "errors": [{"type": error_type, "path": ["createCommitOnBranch"]}],
            }
        return original(endpoint, method, body)

    api.request = request
    before = api.repos["alice/store"]["head"]
    with pytest.raises(OperationError) as error:
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    assert error.value.code == ("NotFound" if error_type == "NOT_FOUND" else "PermissionDenied")
    assert not error.value.retryable
    assert mutations == 1
    assert api.repos["alice/store"]["head"] == before


@pytest.mark.parametrize("failure", ["timeout", "http500", "json"])
def test_graphql_mutation_transport_uncertainty(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """A mutating POST classifies transport and decoding failures as retryable."""

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        return subprocess.CompletedProcess(args, int(failure == "http500"), b"{", b"HTTP 500")

    monkeypatch.setattr(subprocess, "run", run)
    api = GhApi("github.com", "/trusted/gh", {})
    with pytest.raises(OperationError) as error:
        api.request("graphql", "POST", {"query": "mutation { createCommitOnBranch }"})
    assert error.value.code == "Unavailable"
    assert error.value.retryable
