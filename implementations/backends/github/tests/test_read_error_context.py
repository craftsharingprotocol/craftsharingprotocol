"""Read failures identify the first missing resource without exposing request values."""

from dataclasses import replace
from functools import partial

import pytest
from csp_sdk.backend import Backend
from csp_sdk.errors import ErrorDetails, NotFoundError, OperationError, PermissionDeniedError, Resource, ResourceKind
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.rpc.methods import Method
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, revision_files, store_tree

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.repository import Repository
from csp_backend_github.testing.fake_github import FakeGitHub

NOT_FOUND = 1001
INVALID_STORED_DATA = 1008
UNPUBLISHED = "sha256:" + "0" * 64


def read_error(backend: Backend, method: str, params: dict) -> dict:
    """Exercise the JSON-RPC envelope and return only its public failure."""
    reply = dispatch_line(
        Dispatcher(backend),
        dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}),
    )
    assert isinstance(reply, dict)
    assert "result" not in reply
    return reply["error"]


def fail_request(monkeypatch: pytest.MonkeyPatch, api: FakeGitHub, endpoint: str, failure: OperationError) -> None:
    """Inject one host failure while preserving the remaining Git simulation."""
    original = api.request

    def request(target: str, method: str = "GET", body: dict | None = None) -> dict:
        if target == endpoint:
            raise failure
        return original(target, method, body)

    monkeypatch.setattr(api, "request", request)


@pytest.mark.parametrize("method", [Method.STORE_RESOLVE, Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH])
@pytest.mark.parametrize("hidden", [False, True])
def test_missing_or_hidden_store_has_store_context(setup_backend: BackendSetup, method: str, *, hidden: bool) -> None:
    """GitHub's hidden-repository response does not prove whether a store exists."""
    api, backend = setup_backend
    store = STORE if hidden else StoreUri("csp+https://github.com/privateowner/private-store")
    if hidden:
        api.repos["alice/store"]["read"] = False
    params = (
        {"store_uri": str(store)}
        if method == Method.STORE_RESOLVE
        else {"craft_uri": str(CraftUri(store, ID, UNPUBLISHED))}
    )
    if method == Method.CRAFT_ASSET_FETCH:
        params["path"] = "craft_index.json"

    error = read_error(backend, method, params)

    assert error == {
        "code": NOT_FOUND,
        "message": "not-found",
        "data": {"resource": {"kind": "store"}},
    }


@pytest.mark.parametrize("method", [Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH])
def test_missing_craft_precedes_revision_and_file(setup_backend: BackendSetup, method: str) -> None:
    """An absent Craft index is reported before its selected revision or path."""
    _, backend = setup_backend
    backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    params = {"craft_uri": str(CraftUri(STORE, OTHER_ID, UNPUBLISHED))}
    if method == Method.CRAFT_ASSET_FETCH:
        params["path"] = "craft_index.json"

    error = read_error(backend, method, params)

    assert error == {
        "code": NOT_FOUND,
        "message": "not-found",
        "data": {"resource": {"kind": "craft"}},
    }


@pytest.mark.parametrize("method", [Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH])
def test_missing_revision_precedes_file(setup_backend: BackendSetup, method: str) -> None:
    """A published Craft with an unknown digest does not imply a missing file."""
    _, backend = setup_backend
    backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    params = {"craft_uri": str(replace(URI, digest=UNPUBLISHED))}
    if method == Method.CRAFT_ASSET_FETCH:
        params["path"] = "craft_index.json"

    error = read_error(backend, method, params)

    assert error == {
        "code": NOT_FOUND,
        "message": "not-found",
        "data": {"resource": {"kind": "revision"}},
    }


def test_missing_file_has_file_context(setup_backend: BackendSetup) -> None:
    """File context is returned only after the store, Craft, and revision exist."""
    _, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    error = read_error(
        backend,
        Method.CRAFT_ASSET_FETCH,
        {"craft_uri": str(replace(URI, digest=published.revision)), "path": "references/private-filename.md"},
    )
    assert error == {
        "code": NOT_FOUND,
        "message": "not-found",
        "data": {"resource": {"kind": "file"}},
    }


def test_craft_index_is_outside_valid_revision(setup_backend: BackendSetup) -> None:
    """A valid parent lookup precedes rejection of an artifact outside the revision."""
    _, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    error = read_error(
        backend,
        Method.CRAFT_ASSET_FETCH,
        {"craft_uri": str(replace(URI, digest=published.revision)), "path": "craft_index.json"},
    )
    assert error == {
        "code": -32602,
        "message": "Invalid params",
        "data": {"reason": "not_in_revision", "resource": {"kind": "craft_index"}},
    }


@pytest.mark.parametrize(
    "stage",
    [
        "metadata-blob",
        "index-blob",
        "payload-blob",
        "craft-manifest-blob",
        "craft-metadata-blob",
    ],
)
@pytest.mark.parametrize("method", [Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH])
def test_internal_object_404_is_corrupt_store_data(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, stage: str, method: str
) -> None:
    """A missing object referenced by accepted host state is not an absent requested resource."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    tree = store_tree(api)
    prefix = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/"
    endpoints = {
        "metadata-blob": "repos/alice/store/git/blobs/" + tree[".csp_store/csp_store.json"]["sha"],
        "index-blob": "repos/alice/store/git/blobs/" + tree[f".csp_store/crafts/{ID}/craft_index.json"]["sha"],
        "payload-blob": "repos/alice/store/git/blobs/" + tree[prefix + "references/support.md"]["sha"],
        "craft-manifest-blob": "repos/alice/store/git/blobs/" + tree[prefix + "craft_manifest.json"]["sha"],
        "craft-metadata-blob": "repos/alice/store/git/blobs/" + tree[prefix + "CRAFT.md"]["sha"],
    }
    original = api.request

    def truncated(endpoint: str, verb: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, verb, body)
        if endpoint == "graphql":
            info = response["data"]["repository"]
            target = info.get("object") or info["defaultBranchRef"]["target"]
            for key, item in target.items():
                if key.startswith("f") and isinstance(item, dict) and item.get("object"):
                    item["object"]["isTruncated"] = True
        return response

    monkeypatch.setattr(api, "request", truncated)
    fail_request(monkeypatch, api, endpoints[stage], NotFoundError("private-host-diagnostic"))
    params = {"craft_uri": str(replace(URI, digest=published.revision))}
    if method == Method.CRAFT_ASSET_FETCH:
        params["path"] = "references/support.md"

    if method == Method.CRAFT_FETCH and stage == "payload-blob":
        assert Dispatcher(backend).call(method, params)["craft"]["revision"]["digest"] == published.revision
        method = Method.CRAFT_ASSET_FETCH
        params["path"] = "references/support.md"
    error = read_error(backend, method, params)

    resource = {
        "metadata-blob": {"kind": "store"},
        "index-blob": {"kind": "craft_index"},
        "craft-manifest-blob": {"kind": "craft_manifest", "path": "craft_manifest.json"},
        "craft-metadata-blob": {"kind": "craft_metadata", "path": "CRAFT.md"},
        "payload-blob": {"kind": "file", "path": "references/support.md"},
    }.get(stage)
    data = {"data": {"resource": resource}} if resource else {}
    assert error == {"code": INVALID_STORED_DATA, "message": "invalid-stored-data", **data}


def test_listed_missing_payload_is_not_file_not_found(setup_backend: BackendSetup) -> None:
    """A manifest-listed path missing from the stored tree is an integrity failure."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    path = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/CRAFT.md"
    store_tree(api).pop(path)

    error = read_error(
        backend,
        Method.CRAFT_ASSET_FETCH,
        {"craft_uri": str(replace(URI, digest=published.revision)), "path": "references/support.md"},
    )

    assert error["code"] == INVALID_STORED_DATA
    assert error["data"]["resource"]["kind"] == "craft_metadata"
    assert path not in str(error)


@pytest.mark.parametrize(
    "artifact",
    [("craft_manifest.json", "craft_manifest"), ("CRAFT.md", "craft_metadata"), ("references/support.md", "file")],
)
@pytest.mark.parametrize("fault", ["bytes", "mode"])
@pytest.mark.parametrize("transport", ["direct", "rpc"])
@pytest.mark.parametrize("method", [Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH])
def test_corrupt_known_artifact_has_semantic_kind(
    setup_backend: BackendSetup, artifact: tuple[str, str], fault: str, transport: str, method: str
) -> None:
    """Integrity failures identify the artifact that actually failed verification."""
    path, kind = artifact
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    stored = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/{path}"
    entry = store_tree(api)[stored]
    if fault == "mode":
        entry["mode"] = "120000"
    else:
        api.blobs[entry["sha"]] = b"x" * entry["size"]

    uri = replace(URI, digest=published.revision)
    if kind == "file" and method == Method.CRAFT_FETCH:
        if transport == "direct":
            assert backend.operations.fetch(uri).index == published.index
        else:
            assert "result" in dispatch_line(
                Dispatcher(backend),
                dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": {"craft_uri": str(uri)}}),
            )
        return
    if transport == "direct":
        assert backend.operations.fetch_file is not None
        action = (
            partial(backend.operations.fetch, uri)
            if method == Method.CRAFT_FETCH
            else partial(backend.operations.fetch_file, uri, path)
        )
        with pytest.raises(OperationError) as failure:
            action()
        assert failure.value.code == "InvalidStoredData"
        assert failure.value.details.resource.kind == kind
    else:
        params = {"craft_uri": str(uri)}
        if method == Method.CRAFT_ASSET_FETCH:
            params["path"] = "references/support.md" if kind != "file" else path
        error = read_error(backend, method, params)
        assert error["code"] == INVALID_STORED_DATA
        assert error["data"]["resource"]["kind"] == kind
        assert stored not in str(error)


@pytest.mark.parametrize("path", ["references/revisions/nested/CRAFT.md", "references/craft_manifest.json"])
def test_payload_artifact_names_keep_file_kind(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Payload filenames do not turn content into canonical revision metadata."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File(path, b"Supporting material")))
    stored = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/{path}"
    endpoint = "repos/alice/store/git/blobs/" + store_tree(api)[stored]["sha"]
    fail_request(monkeypatch, api, endpoint, NotFoundError("private-host-diagnostic"))

    error = read_error(
        backend, Method.CRAFT_ASSET_FETCH, {"craft_uri": str(replace(URI, digest=published.revision)), "path": path}
    )

    assert error == {
        "code": INVALID_STORED_DATA,
        "message": "invalid-stored-data",
        "data": {"resource": {"kind": "file", "path": path}},
    }


def test_forbidden_repository_hides_existence(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """An initial refusal has the same wire response as an absent repository."""
    api, backend = setup_backend
    fail_request(monkeypatch, api, "graphql", PermissionDeniedError("private-host-diagnostic"))
    error = read_error(backend, Method.STORE_RESOLVE, {"store_uri": str(STORE)})
    assert error == {"code": NOT_FOUND, "message": "not-found", "data": {"resource": {"kind": "store"}}}


@pytest.mark.parametrize("contextual", [False, True])
def test_initial_repository_failure_hides_nested_details(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, contextual: bool
) -> None:
    """A hidden repository cannot disclose a nested revision or a distinct diagnostic reference."""
    api, backend = setup_backend
    details = ErrorDetails(diagnostic_id="a" * 32)
    if contextual:
        details.resource = Resource(kind=ResourceKind.REVISION)
    fail_request(
        monkeypatch,
        api,
        "graphql",
        OperationError.from_code("NotFound", "private-host-diagnostic", details=details),
    )

    error = read_error(backend, Method.STORE_RESOLVE, {"store_uri": str(STORE)})

    assert error["data"] == {"resource": {"kind": "store"}}


def test_internal_missing_blob_preserves_explicit_details(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reclassifying missing stored objects retains bounded backend context."""
    api, _ = setup_backend
    repository = Repository(api, GitHubAddressing("github.com"))
    snapshot = repository.snapshot(STORE)
    path = ".csp_store/csp_store.json"
    details = ErrorDetails(resource=Resource(kind="file"), diagnostic_id="b" * 32)
    endpoint = "repos/alice/store/git/blobs/" + snapshot.entries[path]["sha"]
    fail_request(
        monkeypatch, api, endpoint, OperationError.from_code("NotFound", "private-host-diagnostic", details=details)
    )

    with pytest.raises(OperationError) as failure:
        repository.read(snapshot, path, 1_048_576)

    assert failure.value.code == "InvalidStoredData"
    assert failure.value.public_data() == details.model_dump(by_alias=True, exclude_none=True)
