"""Complete publication inventories, batched blobs and conditional file commits."""

import json
from pathlib import Path

import pytest
from csp_sdk.backend import SearchQuery, SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File
from helpers import ACTOR, OTHER_ID, STORE, URI, BackendSetup, MemoryBytes, make_backend, revision_files

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.repository import Repository
from csp_backend_github.testing.fake_github import FakeGitHub


def mutations(api: FakeGitHub) -> list:
    """Select conditional commit requests for outcome assertions."""
    return [body for path, _, body in api.calls if path == "graphql" and body["query"].startswith("mutation")]


def test_publish_uses_bound_catalog_and_preserves_binary_files(setup_backend: BackendSetup) -> None:
    """Publish exact binary bytes using the bound catalog and one commit."""
    api, backend = setup_backend

    backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))
    files = revision_files(extra=File("references/payload.bin", b"\xff\x00\r\n"))
    api.calls.clear()

    result = backend.operations.publish(URI, files)

    expected_calls = 2
    assert len(api.calls) == expected_calls
    assert len(mutations(api)) == 1
    assert not any(path == "user" or "/git/blobs" in path or "/git/trees/" in path for path, _, _ in api.calls)
    assert backend.operations.fetch(URI).index == result.index
    pinned = CraftUri(STORE, URI.id, result.revision)
    assert backend.operations.fetch_file(pinned, "references/payload.bin") == files.get("references/payload.bin")


def test_publish_reuses_native_blobs_after_restart(tmp_path: Path) -> None:
    """A restarted publication needs only freshness and commit for fully cached inputs."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    backend.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content"))
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()

    result = restarted.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))

    expected_calls = 2
    assert len(api.calls) == expected_calls
    assert len(mutations(api)) == 1
    assert backend.operations.fetch(CraftUri(STORE, OTHER_ID)).index == result.index


@pytest.mark.parametrize("fault", ["orphan", "invalid-index"])
def test_publish_rejects_invalid_neighbor(setup_backend: BackendSetup, fault: str) -> None:
    """An incomplete or malformed neighbor cannot disappear from publication checks."""
    api, backend = setup_backend
    prefix = f".csp_store/crafts/{OTHER_ID}/"
    path = prefix + ("revisions/unlisted/CRAFT.md" if fault == "orphan" else "craft_index.json")
    api.seed("alice/store", api.files("alice/store") | {path: b"{"})
    before = api.repos["alice/store"]["head"]
    api.calls.clear()

    with pytest.raises(OperationError) as error:
        backend.operations.publish(URI, revision_files())

    assert error.value.code == "InvalidStoredData"
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before
    assert mutations(api) == []


@pytest.mark.parametrize(
    "fault", ["missing", "null", "type", "oid", "size", "hash", "binary-flag", "errors", "repository"]
)
def test_invalid_batched_index_cannot_publish(setup_backend: BackendSetup, fault: str) -> None:
    """Reject altered or incomplete blob responses before any authoritative write."""
    api, backend = setup_backend
    backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other", OTHER_ID))
    api.seed("alice/store", api.files("alice/store"))
    api.calls.clear()
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "graphql" and ":object(oid:" in body["query"]:
            info = response["data"]["repository"]
            obj = info["f0"]
            if fault == "missing":
                del info["f0"]
            elif fault == "null":
                info["f0"] = None
            elif fault in {"type", "oid", "size", "hash", "binary-flag"}:
                key, value = {
                    "type": ("__typename", "Tree"),
                    "oid": ("oid", "0" * 40),
                    "size": ("byteSize", obj["byteSize"] + 1),
                    "hash": ("text", "x" * obj["byteSize"]),
                    "binary-flag": ("isBinary", None),
                }[fault]
                obj[key] = value
            elif fault == "errors":
                response["errors"] = [{"type": "FORBIDDEN"}]
            else:
                info["nameWithOwner"] = "someone/else"
        return response

    api.request = request
    before = api.repos["alice/store"]["head"]
    with pytest.raises(OperationError) as error:
        backend.operations.publish(URI, revision_files())
    assert error.value.code == ("PermissionDenied" if fault == "errors" else "InvalidStoredData")
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before
    assert mutations(api) == []


@pytest.mark.parametrize(("count", "budget", "calls"), [(65, 1000, 2), (5, 2, 3)])
def test_blob_batches_are_bounded(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, count: int, budget: int, calls: int
) -> None:
    """Split immutable reads at the alias and decoded-byte budgets."""
    api, _ = setup_backend
    files = api.files("alice/store") | {f"extra/{i}.txt": b"x" for i in range(count)}
    api.seed("alice/store", files)
    monkeypatch.setattr("csp_backend_github.repository.INLINE_BATCH_BYTES", budget)
    repository = Repository(api, GitHubAddressing())
    snapshot = repository.snapshot(STORE)
    api.calls.clear()
    paths = [f"extra/{i}.txt" for i in range(count)]

    repository.prefetch(snapshot, paths)

    assert len(api.calls) == calls
    assert {path: snapshot.contents[path] for path in paths} == dict.fromkeys(paths, b"x")


@pytest.mark.parametrize("reason", ["binary", "truncated"])
def test_binary_or_truncated_blob_uses_complete_rest_read(setup_backend: BackendSetup, reason: str) -> None:
    """Recognized inline limits preserve full binary and text retrieval."""
    api, _ = setup_backend
    raw = b"\xff\x00" if reason == "binary" else b"complete text"
    api.seed("alice/store", api.files("alice/store") | {"extra/payload": raw})
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if reason == "truncated" and endpoint == "graphql" and ":object(oid:" in body["query"]:
            response["data"]["repository"]["f0"]["isTruncated"] = True
        return response

    api.request = request
    repository = Repository(api, GitHubAddressing())
    snapshot = repository.snapshot(STORE)
    api.calls.clear()
    repository.prefetch(snapshot, ["extra/payload"])

    assert repository.read(snapshot, "extra/payload", 100).content == raw
    expected_calls = 2
    assert len(api.calls) == expected_calls
    assert "/git/blobs/" in api.calls[-1][0]


@pytest.mark.parametrize("reason", ["executable", "large"])
def test_git_object_commit_preserves_file_modes(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """Executable and large additions use conditional Git object commits with exact modes."""
    api, backend = setup_backend
    if reason == "large":
        monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    files = revision_files(extra=File("scripts/run.sh", b"#!/bin/sh\nexit 0\n", executable=reason == "executable"))

    result = backend.operations.publish(URI, files)

    assert sum(method == "PATCH" for _, method, _ in api.calls) == 1
    assert mutations(api) == []
    fetched = backend.operations.fetch(URI)
    assert fetched.index == result.index
    pinned = CraftUri(STORE, URI.id, result.revision)
    assert backend.operations.fetch_file(pinned, "scripts/run.sh") == files.get("scripts/run.sh")


@pytest.mark.parametrize("executable", [False, True])
@pytest.mark.parametrize("change", ["actor", "visibility", "branch", "access"])
def test_publication_binds_initial_state_and_checks_native_access(
    setup_backend: BackendSetup, change: str, *, executable: bool
) -> None:
    """Pin caller and branch while GitHub enforces current write permission."""
    api, backend = setup_backend
    files = revision_files(extra=File("scripts/run.sh", b"exit 0\n", executable=executable))
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "graphql" and "f0:file" in body["query"]:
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
    before = api.repos["alice/store"]["head"]
    if change == "access":
        with pytest.raises(OperationError) as error:
            backend.operations.publish(URI, files)
        assert error.value.code == "PermissionDenied"
        assert not error.value.retryable
        assert api.repos["alice/store"]["head"] == before
    else:
        result = backend.operations.publish(URI, files)
        assert result.index.revisions[result.revision].by == ACTOR
        stored = api.files("alice/store")
        assert any(
            json.loads(raw).get("id") == URI.id for path, raw in stored.items() if path.endswith("craft_index.json")
        )
    assert not any(path in {"user", "repos/alice/store"} for path, _, _ in api.calls)
    if executable:
        assert not mutations(api)
        assert [path for path, method, _ in api.calls if method == "PATCH"] == (
            [] if change == "access" else ["repos/alice/store/git/refs/heads/main"]
        )
    else:
        assert len(mutations(api)) == 1
        assert mutations(api)[0]["variables"]["input"]["branch"]["branchName"] == "main"


@pytest.mark.parametrize("fault", ["missing", "parent", "partial-error"])
def test_publication_uncertain_ack_is_not_retried(setup_backend: BackendSetup, fault: str) -> None:
    """A possibly committed publication is retryable, and the identical resend commits nothing."""
    api, backend = setup_backend
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "graphql" and body["query"].startswith("mutation"):
            if fault == "missing":
                response["data"] = None
            elif fault == "parent":
                response["data"]["createCommitOnBranch"]["commit"]["parents"]["nodes"] = []
            else:
                response["errors"] = [{"type": "STALE_DATA", "path": ["createCommitOnBranch"]}]
        return response

    api.request = request
    with pytest.raises(OperationError) as error:
        backend.operations.publish(URI, revision_files())
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert len(mutations(api)) == 1
    current = backend.operations.fetch(URI).index
    assert current.id == URI.id
    head = api.repos["alice/store"]["head"]
    assert backend.operations.publish(URI, revision_files()).index == current
    assert len(mutations(api)) == 1
    assert api.repos["alice/store"]["head"] == head


@pytest.mark.parametrize("raw", [b"evil", b"short", b""])
@pytest.mark.parametrize("source", ["hot", "native"])
def test_prefetch_rejects_corrupt_cached_blobs(
    setup_backend: BackendSetup, raw: bytes, source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retained bytes must match the authorized Git entry before inline reuse."""
    api, _ = setup_backend
    api.seed("alice/store", api.files("alice/store") | {"extra/payload": b"good"})
    cache = MemoryBytes()
    storage = FilesystemSnapshots(tmp_path) if source == "native" else None
    repository = Repository(api, GitHubAddressing(), cache if source == "hot" else None, snapshots=storage)
    snapshot = repository.snapshot(STORE)
    if storage is not None:
        monkeypatch.setattr(storage, "read_file", lambda *_args, **_kwargs: raw)
    entry = snapshot.entries["extra/payload"]
    cache.put(json.dumps(("github.com", snapshot.repository, "blob", entry["sha"])), raw)
    api.calls.clear()

    with pytest.raises(InvalidDataError, match="Git blob hash mismatch"):
        repository.prefetch(snapshot, ["extra/payload"])

    assert "extra/payload" not in snapshot.contents
    assert api.calls == []
