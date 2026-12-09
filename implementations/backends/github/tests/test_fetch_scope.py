"""Fetch sharing preserves integrity, caller isolation, and mutation boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier

import pytest
from csp_sdk.backend import Backend, LifecycleChange
from csp_sdk.errors import InvalidStoredDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.server import serve_streams
from helpers import ID, OTHER_ID, STORE, URI, revision_files, seed, store_tree

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub

MISSING = CraftUri(STORE, "craft_00000000008008000000000000")
OTHER = CraftUri(STORE, OTHER_ID)
TWO_SCOPES = 2
INVALID_STORED_DATA = 1008
NOT_FOUND = 1001


def backend() -> tuple[FakeGitHub, Backend]:
    """Use production composition with two independently verified revisions."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
    assert backend.operations.publish is not None
    backend.operations.publish(URI, revision_files(extra=File("references/example.md", b"Example")))
    backend.operations.publish(OTHER, revision_files("other-helper", OTHER_ID))
    api.calls.clear()
    return api, backend


def frame(uris: list[CraftUri]) -> bytes:
    """Build independent fetch calls with distinct request IDs."""
    return json.dumps(
        [
            {"jsonrpc": "2.0", "id": index, "method": "crafts/fetch", "params": {"craft_uri": str(uri)}}
            for index, uri in enumerate(uris)
        ]
    ).encode()


def outcomes(response: dict | list[dict] | None) -> list[dict]:
    """Order response assertions by request ID rather than arrival order."""
    assert isinstance(response, list)
    return sorted(response, key=lambda item: item["id"])


def heads(api: FakeGitHub, store: StoreUri = STORE) -> int:
    """Count current access and branch queries for the selected store."""
    endpoint = "repos/" + str(store).split("://", 1)[1].split("/", 1)[1] + "/git/ref/heads/main"
    owner, name = str(store).split("://", 1)[1].split("/", 1)[1].split("/")
    return sum(
        path == endpoint
        or (
            path == "graphql"
            and body["variables"].get("owner") == owner
            and body["variables"].get("name") == name
            and "commit" not in body["variables"]
        )
        for path, _, body in api.calls
    )


def test_fetch_frame_validates_store_once_and_retains_item_failures() -> None:
    """Read metadata and authoritative indices once while fetching selected bundles."""
    api, operations = backend()
    response = outcomes(
        dispatch_line(
            Dispatcher(operations),
            frame([URI, MISSING, OTHER]),
        )
    )
    assert "result" in response[0]
    assert response[1]["error"]["code"] == NOT_FOUND
    assert "result" in response[2]
    assert heads(api) == 1
    requested = [
        path
        for target, _, body in api.calls
        if target == "graphql"
        for key, path in body["variables"].items()
        if key.startswith("p")
    ]
    for identity in (ID, OTHER_ID):
        assert requested.count(f".csp_store/crafts/{identity}/craft_index.json") == 1


def test_account_change_in_a_fetch_batch_keeps_stdio_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discard results when shared credentials change and preserve request validation failures."""
    api, backend_registration = backend()
    request = api.request

    def switch_account(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        api.actor = "bob"
        return request(endpoint, method, body)

    monkeypatch.setattr(api, "request", switch_account)
    batch = json.loads(frame([URI, MISSING, OTHER, URI]))
    batch[2]["params"]["craft_uri"] = None
    del batch[3]["id"]
    discover = {"jsonrpc": "2.0", "id": "following", "method": "rpc.discover"}
    source = BytesIO(json.dumps(batch).encode() + b"\n" + json.dumps(discover).encode() + b"\n")
    destination = BytesIO()

    serve_streams(backend_registration, source, destination)

    response, following = map(json.loads, destination.getvalue().splitlines())
    first, second, third = outcomes(response)
    for reply in (first, second):
        assert reply["error"] == {
            "code": 1010,
            "message": "unauthenticated",
            "data": {"reason": "authentication_changed"},
        }
    assert third["error"]["data"] == {"reason": "null_not_allowed", "parameter": "/craft_uri"}
    assert following["id"] == "following"
    assert "result" in following


def test_file_frame_shares_access_and_rechecks_next_frame() -> None:
    """File batches share a current snapshot without authorizing subsequent frames."""
    api, operations = backend()
    current = operations.operations.fetch(URI).index.default_revision_digest
    pinned = CraftUri(STORE, ID, current)
    requests = json.loads(frame([pinned, CraftUri(STORE, MISSING.id, current), pinned]))
    for request in requests:
        request["method"] = "crafts/assets/fetch"
        request["params"]["path"] = "references/example.md"
    raw = json.dumps(requests).encode()
    api.calls.clear()
    dispatcher = Dispatcher(operations)
    response = outcomes(dispatch_line(dispatcher, raw))
    assert "result" in response[0]
    assert response[1]["error"]["code"] == NOT_FOUND
    assert "result" in response[2]
    assert heads(api) == 1
    api.repos["alice/store"]["read"] = False
    response = outcomes(dispatch_line(dispatcher, raw))
    assert all(item["error"]["code"] == NOT_FOUND for item in response)
    assert heads(api) > 1


@pytest.mark.parametrize("method", ["fetch", "fetch_file"])
def test_addressed_read_does_not_download_unrelated_indices(method: str) -> None:
    """Unrelated corrupt indices do not add blob reads or block an addressed Craft."""
    api, operations = backend()
    current = operations.operations.fetch(URI).index.default_revision_digest
    tree = store_tree(api)
    unrelated = tree[f".csp_store/crafts/{OTHER_ID}/craft_index.json"]
    unrelated.update(sha=api.blob(b"{}"), size=len(b"{}"))
    other = "repos/alice/store/git/blobs/" + unrelated["sha"]
    api.calls.clear()
    if method == "fetch":
        assert operations.operations.fetch(URI).index.default_revision_digest == current
    else:
        assert operations.operations.fetch_file is not None
        assert operations.operations.fetch_file(CraftUri(STORE, ID, current), "CRAFT.md").path == "CRAFT.md"
    paths = [
        value
        for _, _, body in api.calls
        if body
        for key, value in body.get("variables", {}).items()
        if key.startswith("p")
    ]
    assert paths.count(f".csp_store/crafts/{ID}/craft_index.json") == 1
    assert f".csp_store/crafts/{OTHER_ID}/craft_index.json" not in paths
    assert all(path != other for path, _, _ in api.calls)


def test_index_failure_is_cached_per_craft_within_frame() -> None:
    """A malformed index fails only its addressed items and is downloaded once."""
    api, operations = backend()
    entry = store_tree(api)[f".csp_store/crafts/{ID}/craft_index.json"]
    entry.update(sha=api.blob(b"{}"), size=len(b"{}"))
    api.calls.clear()
    response = outcomes(
        dispatch_line(
            Dispatcher(operations),
            frame([URI, URI, OTHER]),
        )
    )
    assert response[0]["error"]["code"] == INVALID_STORED_DATA
    assert response[1]["error"]["code"] == INVALID_STORED_DATA
    assert "result" in response[2]
    assert (
        sum(
            body["variables"].get("p1", "").endswith(ID + "/craft_index.json")
            for target, _, body in api.calls
            if target == "graphql"
        )
        == 1
    )
    assert heads(api) == 1


def test_repeated_targeted_reads_share_only_their_requested_index() -> None:
    """One scope shares its requested index while every file keeps its verification."""
    api, operations = backend()
    current = operations.operations.fetch(URI).index.default_revision_digest
    tree = store_tree(api)
    index_endpoint = "repos/alice/store/git/blobs/" + tree[f".csp_store/crafts/{ID}/craft_index.json"]["sha"]
    other_endpoint = "repos/alice/store/git/blobs/" + tree[f".csp_store/crafts/{OTHER_ID}/craft_index.json"]["sha"]
    manifest = f".csp_store/crafts/{ID}/revisions/{current[7:]}/craft_manifest.json"
    manifest_endpoint = "repos/alice/store/git/blobs/" + tree[manifest]["sha"]
    assert operations.operations.fetch_scope is not None
    assert operations.operations.fetch_file is not None
    api.calls.clear()
    with operations.operations.fetch_scope():
        operations.operations.fetch(URI)
        operations.operations.fetch_file(CraftUri(STORE, ID, current), "CRAFT.md")
    assert all(path != index_endpoint for path, _, _ in api.calls)
    assert all(path != other_endpoint for path, _, _ in api.calls)
    assert all(path != manifest_endpoint for path, _, _ in api.calls)


@pytest.mark.parametrize("first", ["fetch", "fetch_file"])
def test_mixed_fetch_frame_keeps_one_commit(first: str) -> None:
    """An external write cannot change the snapshot midway through either read order."""
    api, operations = backend()
    index = operations.operations.fetch(URI).index
    pinned = CraftUri(STORE, ID, index.default_revision_digest)
    original_head = api.repos["alice/store"]["head"]
    original_tree = api.commits[original_head]["tree"]["sha"]
    writer = BackendFactory().github(apis={"github.com": api}, cache_enabled=False)
    with operations.operations.fetch_scope():
        if first == "fetch":
            operations.operations.fetch(URI)
        else:
            operations.operations.fetch_file(pinned, "CRAFT.md")
        writer.operations.deprecate(URI, LifecycleChange("External change"), index.digest)
        api.calls.clear()
        if first == "fetch":
            operations.operations.fetch_file(pinned, "CRAFT.md")
            assert all(original_tree in path for path, _, _ in api.calls if "/git/trees/" in path)
        else:
            assert operations.operations.fetch(URI).index.digest == index.digest
        assert heads(api) == 0
    assert operations.operations.fetch(URI).index.digest != index.digest


def test_next_frame_rechecks_access() -> None:
    """A successful prior frame cannot authorize a subsequent read."""
    api, operations = backend()
    dispatcher = Dispatcher(operations)
    request = frame([URI, OTHER])
    assert all("result" in item for item in outcomes(dispatch_line(dispatcher, request)))
    api.repos["alice/store"]["read"] = False
    response = outcomes(dispatch_line(dispatcher, request))
    assert all(item["error"]["code"] == NOT_FOUND for item in response)
    api.repos["alice/store"]["read"] = True
    assert all("result" in item for item in outcomes(dispatch_line(dispatcher, request)))
    assert heads(api) == TWO_SCOPES * 2


def test_invalid_store_is_checked_once_and_other_store_survives() -> None:
    """A store-level failure is shared only by that store's requested items."""
    api, operations = backend()
    healthy = StoreUri("csp+https://github.com/alice/healthy")
    seed(api, "alice/healthy")
    assert operations.operations.publish is not None
    operations.operations.publish(CraftUri(healthy, ID), revision_files())
    entry = store_tree(api)[".csp_store/csp_store.json"]
    entry.update(sha=api.blob(b"{}"), size=len(b"{}"))
    api.calls.clear()
    response = outcomes(
        dispatch_line(
            Dispatcher(operations),
            frame([URI, OTHER, CraftUri(healthy, ID)]),
        )
    )
    assert response[0]["error"]["code"] == INVALID_STORED_DATA
    assert response[1]["error"]["code"] == INVALID_STORED_DATA
    assert "result" in response[2]
    assert heads(api) == 1
    assert heads(api, healthy) == 1


def test_corrupt_revision_does_not_skip_other_bundle_verification() -> None:
    """Sharing an index never substitutes for verifying each requested revision."""
    api, operations = backend()
    index = operations.operations.fetch(URI).index
    path = f".csp_store/crafts/{ID}/revisions/{index.default_revision_digest[7:]}/CRAFT.md"
    entry = store_tree(api)[path]
    api.blobs[entry["sha"]] = b"x" * entry["size"]
    api.calls.clear()
    response = outcomes(
        dispatch_line(
            Dispatcher(operations),
            frame([URI, OTHER]),
        )
    )
    assert response[0]["error"]["code"] == INVALID_STORED_DATA
    assert "result" in response[1]
    assert heads(api) == 1


def test_mixed_write_batch_reads_publication_state_again() -> None:
    """A read after a mutation must not reuse the pre-mutation index."""
    _, operations = backend()
    index = operations.operations.fetch(URI).index
    fetch = json.loads(frame([URI]))[0]
    write = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "crafts/deprecate",
        "params": {
            "craft_uri": str(URI),
            "expected_index_digest": index.digest,
            "reason": "Retired",
        },
    }
    response = dispatch_line(
        Dispatcher(operations),
        json.dumps([{**fetch, "id": 1}, write, {**fetch, "id": 3}]).encode(),
    )
    assert isinstance(response, list)
    assert "result" in response[1]
    before = response[0]["result"]["craft"]
    after = response[2]["result"]["craft"]
    assert "deprecated" not in before["index"]
    assert after["index"]["deprecated"]["reason"] == "Retired"


def test_parallel_scopes_do_not_share_validation_state() -> None:
    """Independent callers validate their own store access even when interleaved."""
    api, operations = backend()
    barrier = Barrier(TWO_SCOPES)
    assert operations.operations.fetch_scope is not None

    def read() -> None:
        assert operations.operations.fetch_scope is not None
        with operations.operations.fetch_scope():
            operations.operations.fetch(URI)
            barrier.wait(timeout=5)
            operations.operations.fetch(OTHER)

    with ThreadPoolExecutor(max_workers=TWO_SCOPES) as pool:
        list(pool.map(lambda _: read(), range(TWO_SCOPES)))
    assert heads(api) == TWO_SCOPES


@pytest.mark.parametrize("path", [".csp_store/csp_store.json", f".csp_store/crafts/{ID}/craft_index.json"])
def test_failed_read_cannot_relax_control_file_modes(path: str) -> None:
    """Bytes retained before a validation failure still enforce control-file modes."""
    api, operations = backend()
    current = operations.operations.fetch(URI).index.default_revision_digest
    store_tree(api)[path]["mode"] = "100755"
    with operations.operations.fetch_scope():
        with pytest.raises(InvalidStoredDataError):
            operations.operations.fetch_file(CraftUri(STORE, ID, current), "CRAFT.md")
        with pytest.raises(InvalidStoredDataError):
            operations.operations.fetch(URI)
