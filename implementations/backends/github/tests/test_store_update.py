"""Admin-only metadata changes preserve exact bytes, reviewed values, and unrelated objects."""

import json
from copy import deepcopy

import pytest
from csp_sdk.backend.store import store_submission
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc.dispatch import Dispatcher
from helpers import STORE, URI, BackendSetup, revision_files

from csp_backend_github.transactions import StoreWriter


def _replacement(raw: bytes, description: str) -> bytes:
    """Change one reviewed field so the submission differs from current metadata."""
    return json.dumps({**json.loads(raw), "description": description}).encode()


@pytest.mark.parametrize("store", [STORE, StoreUri("csp+https://github.com/Alice/Store")])
def test_exact_bytes_and_reviewed_values(setup_backend: BackendSetup, store: StoreUri) -> None:
    """Ignore insignificant JSON formatting while preserving every other store file."""
    api, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    before = api.files("alice/store")
    expected = store_submission(STORE, backend.operations.resolve(STORE).store_metadata)
    replacement = (
        json.dumps(
            {"csp_spec": "0.19.0", **expected, "description": "Reviewed café replacement"}, indent=4, ensure_ascii=False
        )
        .encode()
        .replace(b"\n", b"\r\n")
        + b"\r\n"
    )
    committed = backend.operations.update_store(
        store, replacement, store_metadata_digest(json.dumps(dict(reversed(list(expected.items())))).encode())
    )
    assert committed == store_metadata_digest(replacement)
    after = api.files("alice/store")
    assert after.pop(".csp_store/csp_store.json") == replacement
    before.pop(".csp_store/csp_store.json")
    assert before == after
    assert backend.operations.resolve(STORE).store_metadata == replacement
    head = api.repos["alice/store"]["head"]
    stale_digest = store_metadata_digest(json.dumps(expected).encode())
    assert backend.operations.update_store(STORE, replacement, stale_digest) == committed
    assert api.repos["alice/store"]["head"] == head
    other = _replacement(replacement, "Another description")
    with pytest.raises(OperationError) as stale:
        backend.operations.update_store(STORE, other, stale_digest)
    assert stale.value.code == "PreconditionFailed"
    assert not stale.value.retryable


@pytest.mark.parametrize("transport", ["direct", "rpc"])
def test_alias_update_commits_canonical_metadata_once(setup_backend: BackendSetup, transport: str) -> None:
    """An alias replacement stays resolvable and its stale replay stages no Git objects."""
    api, backend = setup_backend
    alias = StoreUri("csp+https://github.com/Alice/Store")
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_metadata_digest(raw)
    document = {**json.loads(raw), "description": "Updated through an alias"}
    committed = store_metadata_digest(json.dumps(document).encode())
    replacement = json.dumps({**document, "uri": str(alias)}).encode()
    fields = {key: value for key, value in document.items() if key not in {"uri", "csp_spec"}}
    dispatcher = Dispatcher(backend, strict=True)

    def update() -> str:
        if transport == "direct":
            return backend.operations.update_store(alias, replacement, expected)
        return dispatcher.call(
            "stores/update",
            {"store_uri": str(alias), "metadata": fields, "expected_metadata_digest": expected},
        )["store"]["metadata_digest"]

    assert update() == committed
    assert json.loads(backend.operations.resolve(alias).store_metadata) == document
    head = api.repos["alice/store"]["head"]
    api.calls.clear()
    assert update() == committed
    assert api.repos["alice/store"]["head"] == head
    assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)


def test_update_rejects_unrelated_metadata_uri_before_access(setup_backend: BackendSetup) -> None:
    """Rebinding a submitted alias requires it to identify the addressed repository."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    submission = json.dumps({**json.loads(raw), "uri": "csp+https://github.com/alice/other"}).encode()
    api.calls.clear()
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(STORE, submission, store_metadata_digest(raw))
    assert error.value.code == "InvalidSubmission"
    assert api.calls == []


def test_writer_without_admin_cannot_update(setup_backend: BackendSetup) -> None:
    """Craft write access does not authorize store metadata administration."""
    api, backend = setup_backend
    api.repos["alice/store"]["admin"] = False
    raw = backend.operations.resolve(STORE).store_metadata
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(STORE, raw, store_metadata_digest(raw))
    assert error.value.code == "PermissionDenied"
    assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)


def test_admin_revocation_during_staging(setup_backend: BackendSetup) -> None:
    """Recheck admin permission immediately before advancing the branch."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    replacement = _replacement(raw, "Revoked during staging")
    head = api.repos["alice/store"]["head"]
    request = api.request

    def revoke(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(endpoint, method, body)
        if method == "POST" and endpoint.endswith("git/commits"):
            api.repos["alice/store"]["admin"] = False
        return result

    api.request = revoke
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(STORE, replacement, store_metadata_digest(raw))
    assert error.value.code == "PermissionDenied"
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == head


def test_update_rejects_other_host_before_access(setup_backend: BackendSetup) -> None:
    """A registration never probes another host while administering a store."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_submission(STORE, raw)
    api.calls.clear()
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(
            StoreUri("csp+https://other.example/alice/store"), raw, store_metadata_digest(json.dumps(expected).encode())
        )
    assert error.value.code == "InvalidParameter"
    assert error.value.reason == "backend_scope_mismatch"
    assert api.calls == []


def test_concurrent_craft_publication_is_retained(setup_backend: BackendSetup) -> None:
    """Retry a confirmed branch conflict when the reviewed metadata still matches."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_submission(STORE, raw)
    replacement = json.dumps({"csp_spec": "0.19.0", **expected, "description": "Concurrent update"}).encode()
    api.before_patch = lambda: backend.operations.publish(URI, revision_files())
    backend.operations.update_store(STORE, replacement, store_metadata_digest(json.dumps(expected).encode()))
    assert {file.path: file for file in backend.operations.fetch(URI).files.files} == {
        file.path: file for file in revision_files().files
    }
    assert backend.operations.resolve(STORE).store_metadata == replacement


def test_uncertain_update_does_not_retry(setup_backend: BackendSetup) -> None:
    """An identical resend succeeds after an applied replacement lost its acknowledgement."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_submission(STORE, raw)
    replacement = json.dumps({"csp_spec": "0.19.0", **expected, "description": "Unknown acknowledgement"}).encode()
    api.uncertain = True
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(STORE, replacement, store_metadata_digest(json.dumps(expected).encode()))
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    api.uncertain = False
    assert backend.operations.resolve(STORE).store_metadata == replacement
    head = api.repos["alice/store"]["head"]
    assert backend.operations.update_store(
        STORE, replacement, store_metadata_digest(json.dumps(expected).encode())
    ) == store_metadata_digest(replacement)
    assert api.repos["alice/store"]["head"] == head
    assert sum(method == "PATCH" for _, method, _ in api.calls) == 1


def test_concurrent_metadata_change_is_not_merged(setup_backend: BackendSetup) -> None:
    """A fresh snapshot after a push conflict must still match the reviewed metadata."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_submission(STORE, raw)
    competing = json.dumps({"csp_spec": "0.19.0", **expected, "description": "Other administrator"}).encode()
    api.before_patch = lambda: backend.operations.update_store(
        STORE, competing, store_metadata_digest(json.dumps(expected).encode())
    )
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(
            STORE, _replacement(raw, "Reviewed replacement"), store_metadata_digest(json.dumps(expected).encode())
        )
    assert error.value.code == "PreconditionFailed"
    assert backend.operations.resolve(STORE).store_metadata == competing


def test_reviewed_tag_order_is_preserved(setup_backend: BackendSetup) -> None:
    """A reordered tag array is a meaningful change in the metadata precondition."""
    api, backend = setup_backend
    files = api.files("alice/store")
    document = json.loads(files[".csp_store/csp_store.json"])
    document["tags"] = ["first", "second"]
    raw = json.dumps(document).encode()
    api.seed("alice/store", {**files, ".csp_store/csp_store.json": raw})
    expected = store_submission(STORE, raw)
    expected["tags"].reverse()
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(
            STORE, _replacement(raw, "Reordered tags"), store_metadata_digest(json.dumps(expected).encode())
        )
    assert error.value.code == "PreconditionFailed"
    assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)


@pytest.mark.parametrize("field", ["guidelines", "tags"])
def test_reviewed_values_preserve_strings_and_array_order(setup_backend: BackendSetup, field: str) -> None:
    """Meaningful field differences reject before any Git objects are staged."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    expected = deepcopy(store_submission(STORE, raw))
    expected[field] = "Different guidelines" if field == "guidelines" else ["different"]
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(
            STORE, _replacement(raw, "Reviewed values"), store_metadata_digest(json.dumps(expected).encode())
        )
    assert error.value.code == "PreconditionFailed"
    assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)


def test_unrelated_branch_contention_is_retryable(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exhausted branch retries back off and preserve a still-valid metadata precondition."""
    api, backend = setup_backend
    waits: list[int] = []
    monkeypatch.setattr(StoreWriter, "backoff", lambda _writer, attempt: waits.append(attempt))
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_submission(STORE, raw)

    def advance() -> None:
        repo = api.repos["alice/store"]
        parent = repo["head"]
        repo["head"] = api.request(
            "repos/alice/store/git/commits",
            "POST",
            {"tree": api.commits[parent]["tree"]["sha"], "parents": [parent]},
        )["sha"]
        api.before_patch = advance

    api.before_patch = advance
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(
            STORE, _replacement(raw, "Contended"), store_metadata_digest(json.dumps(expected).encode())
        )
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert waits == [0, 1, 2, 3]
    assert backend.operations.resolve(STORE).store_metadata == raw


@pytest.mark.parametrize("submitted", [False, True])
def test_unsupported_store_version_keeps_data_boundary(setup_backend: BackendSetup, *, submitted: bool) -> None:
    """Unsupported stored metadata and unsupported submissions have different errors."""
    api, backend = setup_backend
    raw = backend.operations.resolve(STORE).store_metadata
    expected = store_submission(STORE, raw)
    future = json.dumps({**json.loads(raw), "csp_spec": "1.0.0"}).encode()
    if not submitted:
        api.seed("alice/store", {**api.files("alice/store"), ".csp_store/csp_store.json": future})
    with pytest.raises(OperationError) as error:
        backend.operations.update_store(
            STORE, future if submitted else raw, store_metadata_digest(json.dumps(expected).encode())
        )
    assert error.value.code == ("InvalidSubmission" if submitted else "UnsupportedSpecVersion")
    assert not error.value.retryable
