"""GitHub branch conflicts, revalidation, and uncertain commits."""

import json
from functools import partial

import pytest
from csp_sdk.backend import CraftListRequest, DeletionChange, LifecycleChange, LifecycleClear
from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File
from helpers import (
    ID,
    OTHER_ID,
    STORE,
    URI,
    BackendSetup,
    revision_files,
    store_tree,
)

from csp_backend_github.api import RefUpdateRejectedError


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
@pytest.mark.parametrize("clear", [False, True])
def test_lifecycle_reads_only_affected_index(setup_backend: BackendSetup, operation: str, *, clear: bool) -> None:
    """A current catalog avoids unrelated index payload reads during lifecycle changes."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    backend.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("other-craft", OTHER_ID))
    uri = URI if operation == "deprecate" else CraftUri(STORE, ID, first.revision)
    change = getattr(backend.operations, operation)
    state = LifecycleChange("Retired")
    if clear:
        first = change(uri, state, first.index.digest)
    tree = store_tree(api)
    other = tree[f".csp_store/crafts/{OTHER_ID}/craft_index.json"]
    before = api.files("alice/store")
    api.calls.clear()

    result = change(uri, LifecycleClear("Review complete") if clear else state, first.index.digest)

    expected_calls = 2
    assert len(api.calls) == expected_calls
    assert all(path == "graphql" for path, _, _ in api.calls)
    assert not any(other["sha"] in body["query"] for path, _, body in api.calls if path == "graphql")
    after = api.files("alice/store")
    index_path = f".csp_store/crafts/{ID}/craft_index.json"
    assert json.loads(after.pop(index_path)) == result.index.document()
    before.pop(index_path)
    before.pop(".csp_store/crafts_catalog.json")
    after.pop(".csp_store/crafts_catalog.json")
    assert after == before
    event = result.index.deprecated if operation == "deprecate" else result.index.revisions[result.revision].revoked
    assert (event is None) == clear


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
@pytest.mark.parametrize("failure", ["stale", "index", "missing-index"])
def test_lifecycle_rejections_do_not_stage_objects(setup_backend: BackendSetup, operation: str, failure: str) -> None:
    """Targeted reads still enforce precondition and authoritative index checks."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    uri = URI if operation == "deprecate" else CraftUri(STORE, ID, first.revision)
    state = LifecycleChange("Retired")
    expected = "sha256:" + "0" * 64 if failure == "stale" else first.index.digest
    path = f".csp_store/crafts/{ID}/craft_index.json"
    if failure == "index":
        store_tree(api)[path].update(sha=api.blob(b"{"), size=1)
    elif failure == "missing-index":
        store_tree(api).pop(path)
    before = api.repos["alice/store"]["head"]
    api.calls.clear()

    with pytest.raises(OperationError) as error:
        getattr(backend.operations, operation)(uri, state, expected)

    assert error.value.code == {"stale": "PreconditionFailed"}.get(failure, "InvalidStoredData")
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before
    assert all(method == "GET" or path == "graphql" for path, method, _ in api.calls)


def test_lifecycle_retry_preserves_unrelated_change(setup_backend: BackendSetup) -> None:
    """A branch conflict rereads the target and preserves another Craft's retirement."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files())
    other = CraftUri(STORE, OTHER_ID)
    second = backend.operations.publish(other, revision_files("other-craft", OTHER_ID))
    state = LifecycleChange("Retired")
    api.before_patch = lambda: backend.operations.deprecate(other, state, second.index.digest)

    result = backend.operations.deprecate(URI, state, first.index.digest)

    assert backend.operations.fetch(URI).index == result.index
    assert backend.operations.fetch(other).index.deprecated.reason == state.reason


@pytest.mark.parametrize("object_commit", [False, True])
class TestConcurrentWrites:
    """Conditional writes preserve competing changes and classify uncertain results."""

    def test_unrelated_concurrent_writer_is_preserved(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
    ) -> None:
        """Retry against a new head without discarding another Craft."""
        api, backend = setup_backend
        if object_commit:
            monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
        other = CraftUri(STORE, OTHER_ID)
        api.before_patch = lambda: backend.operations.publish(other, revision_files("other-craft", OTHER_ID))
        backend.operations.publish(URI, revision_files())
        assert backend.operations.fetch(other).index.id == OTHER_ID
        assert backend.operations.fetch(URI).index.id == ID
        expected_updates = 3  # Initial conflict, concurrent publication, and successful retry.
        assert (
            sum(
                method == "PATCH" or (path == "graphql" and body["query"].startswith("mutation"))
                for path, method, body in api.calls
            )
            == expected_updates
        )

    def test_concurrent_publications_can_share_a_name(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
    ) -> None:
        """Keep both same-name Crafts when one publishes during the other's attempt."""
        api, backend = setup_backend
        if object_commit:
            monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
        api.before_patch = lambda: backend.operations.publish(
            CraftUri(STORE, OTHER_ID), revision_files(identity=OTHER_ID)
        )
        backend.operations.publish(URI, revision_files())

        first = backend.operations.list_crafts(CraftListRequest(STORE, limit=1))
        second = backend.operations.list_crafts(CraftListRequest(STORE, limit=1, cursor=first.next_cursor))
        entries = [first.crafts[0], second.crafts[0]]
        assert [entry.name for entry in entries] == ["retry-helper", "retry-helper"]
        assert [entry.uri.id for entry in entries] == sorted([ID, OTHER_ID])
        assert second.next_cursor is None

    def test_same_craft_concurrent_change_is_not_merged(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
    ) -> None:
        """Reject lifecycle writes when the reviewed index changes."""
        api, backend = setup_backend
        if object_commit:
            monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
        first = backend.operations.publish(URI, revision_files())
        state = LifecycleChange("Concurrent retirement")
        api.before_patch = lambda: backend.operations.deprecate(URI, state, first.index.digest)
        with pytest.raises(OperationError) as error:
            backend.operations.revoke(
                CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), first.index.digest
            )
        assert error.value.code == "PreconditionFailed"
        result = backend.operations.fetch(URI)
        assert result.index.deprecated.document() == {
            "at": result.index.updated_at,
            "by": "github.com/alice",
            **state.document(),
        }
        assert result.index.revisions[first.revision].revoked is None

    def test_uncertain_commit_is_not_retried(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
    ) -> None:
        """An uncertain write is retryable, and the identical resend commits nothing more."""
        api, backend = setup_backend
        if object_commit:
            monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
        api.uncertain = True
        with pytest.raises(OperationError) as error:
            backend.operations.publish(URI, revision_files())
        assert error.value.code == "Unavailable"
        assert error.value.retryable
        api.uncertain = False
        head = api.repos["alice/store"]["head"]
        published = backend.operations.publish(URI, revision_files())
        assert published.index == backend.operations.fetch(URI).index
        assert api.repos["alice/store"]["head"] == head
        assert (
            sum(
                method == "PATCH" or (path == "graphql" and body["query"].startswith("mutation"))
                for path, method, body in api.calls
            )
            == 1
        )


def test_dependency_failure_is_not_retried(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """An ordinary dependency failure cannot authorize another branch update."""
    api, backend = setup_backend

    def unconfirmed() -> None:
        raise UnavailableError("unconfirmed branch response")

    api.before_patch = unconfirmed
    monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    with pytest.raises(OperationError) as error:
        backend.operations.publish(URI, revision_files())
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert sum(method == "PATCH" for _, method, _ in api.calls) == 1


def test_object_commit_uses_initial_branch_without_access_rechecks(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Object staging keeps the selected branch while GitHub enforces write access."""
    api, backend = setup_backend
    monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = original(endpoint, method, body)
        if method == "POST" and endpoint.endswith("git/commits"):
            api.repos["alice/store"]["default_branch"] = "release"
        return result

    api.request = request
    result = backend.operations.publish(URI, revision_files())
    assert result.index.id == ID
    assert [path for path, method, _ in api.calls if method == "PATCH"] == ["repos/alice/store/git/refs/heads/main"]
    assert not any(path in {"user", "repos/alice/store"} for path, _, _ in api.calls)


@pytest.mark.parametrize("operation", ["publish", "update", "deprecate", "revoke", "delete", "delete_revision"])
def test_exhausted_contention_is_unavailable(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """Internal retries cannot invalidate an unchanged caller precondition."""
    api, backend = setup_backend
    first = backend.operations.publish(URI, revision_files()) if operation != "publish" else None
    if operation == "delete_revision":
        assert first is not None
        index = backend.operations.update(
            URI, revision_files("next-revision", prior=revision_files()), first.index.digest
        ).index
    original_head = api.repos["alice/store"]["head"]
    attempts = []

    def rejected(*_args: object, **_kwargs: object) -> None:
        attempts.append(1)
        raise RefUpdateRejectedError("competing branch update")

    monkeypatch.setattr("csp_backend_github.repository.Repository.commit", rejected)
    monkeypatch.setattr(api, "rewrite_history", rejected)
    if first is None:
        change = partial(backend.operations.publish, URI, revision_files())
    elif operation == "update":
        change = partial(backend.operations.update, URI, revision_files(prior=revision_files()), first.index.digest)
    elif operation == "delete":
        change = partial(backend.operations.delete, URI, DeletionChange(), first.index.digest)
    elif operation == "delete_revision":
        change = partial(
            backend.operations.delete_revision, CraftUri(STORE, ID, first.revision), DeletionChange(), index.digest
        )
    else:
        uri = CraftUri(STORE, ID, first.revision) if operation == "revoke" else URI
        change = partial(getattr(backend.operations, operation), uri, LifecycleChange("Retired"), first.index.digest)
    maximum_attempts = 4
    with pytest.raises(UnavailableError) as error:
        change()
    assert error.value.retryable
    assert len(attempts) == maximum_attempts
    assert api.repos["alice/store"]["head"] == original_head


def test_stationary_head_rejection_is_not_retried(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository policy rejection cannot be resolved by repeating the publication."""
    api, backend = setup_backend
    monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    original_head = api.repos["alice/store"]["head"]

    def rejected() -> None:
        raise RefUpdateRejectedError("branch protected")

    api.before_patch = rejected
    with pytest.raises(OperationError) as error:
        backend.operations.publish(URI, revision_files())
    assert error.value.code == "PermissionDenied"
    assert not error.value.retryable
    assert sum(method == "PATCH" for _, method, _ in api.calls) == 1
    assert api.repos["alice/store"]["head"] == original_head


@pytest.mark.parametrize("object_commit", [False, True])
def test_retries_reuse_binary_blobs_and_inline_text(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
) -> None:
    """A competing commit does not invalidate immutable objects already created."""
    api, backend = setup_backend
    if object_commit:
        monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    payload = File("references/payload.bin", b"\xff\x00")
    api.before_patch = lambda: backend.operations.publish(
        CraftUri(STORE, OTHER_ID), revision_files("other-craft", OTHER_ID)
    )
    published = backend.operations.publish(URI, revision_files(extra=payload))
    assert sum(path.endswith("/git/blobs") and method == "POST" for path, method, _ in api.calls) == (
        1 if object_commit else 0
    )
    assert backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), payload.path) == payload
    assert backend.operations.fetch(CraftUri(STORE, OTHER_ID)).index.id == OTHER_ID
