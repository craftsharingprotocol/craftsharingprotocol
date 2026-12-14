"""Store namespace authorization, visibility, and unconfirmed initialization."""

import json
import subprocess

import httpx
import pytest
from csp_sdk.backend import SearchRequest, StoreAudience, StoreCreateResult
from csp_sdk.errors import (
    InvalidParameterError,
    InvalidSubmissionError,
    OperationError,
    PermissionDeniedError,
    UnavailableError,
)
from csp_sdk.model import StoreUri
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc.dispatch import INVALID_PARAMS, Dispatcher, RpcError, dispatch_line
from helpers import BackendSetup

from csp_backend_github.api import GhApi, HttpApi, RefUpdateRejectedError
from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub

STORE = StoreUri("csp+https://github.com/alice/new-private-store")


def metadata(store: StoreUri = STORE) -> bytes:
    """Provide exact independently authored metadata bytes for a new store."""
    return (
        json.dumps(
            {
                "csp_spec": "0.19.0",
                "uri": str(store),
                "name": "private-store",
                "description": "Private protocol test",
                "guidelines": "Reviewed content only",
                "tags": [],
                "curator": {"uri": "github.com/alice"},
            },
            indent=2,
        ).encode()
        + b"\n"
    )


@pytest.mark.parametrize(
    ("owner", "visibility"),
    [("alice", "private"), ("alice", "public"), ("acme", "private"), ("acme", "public"), ("acme", "internal")],
)
def test_create_empty_store(setup_backend: BackendSetup, owner: str, visibility: str) -> None:
    """Initialize a readable, searchable store and assign the creating user admin access."""
    api, backend = setup_backend
    store = StoreUri(f"csp+https://github.com/{owner}/new-store")
    raw = metadata(store)
    result = backend.operations.create_store(
        store,
        raw,
        StoreAudience(
            scope="shared"
            if owner == "acme" and visibility == "private"
            else {"private": "personal", "internal": "organization", "public": "public"}[visibility]
        ),
    )
    assert result == StoreCreateResult(
        store_uri=store,
        browser_url=f"https://github.com/{owner}/new-store",
        store_metadata_digest=store_metadata_digest(raw),
        store_audience=StoreAudience(
            scope="shared"
            if owner == "acme" and visibility == "private"
            else {"private": "personal", "internal": "organization", "public": "public"}[visibility]
        ),
    )
    assert backend.operations.resolve(store).store_metadata == raw
    assert backend.operations.resolve(store).store_audience.scope == (
        "shared"
        if owner == "acme" and visibility == "private"
        else {"private": "personal", "internal": "organization", "public": "public"}[visibility]
    )
    page = backend.operations.search(SearchRequest(stores=(store,)))
    assert page.hits == ()
    assert page.errors == ()
    readme = api.files(f"{owner}/new-store")[".csp_store/README.md"]
    assert b"Craft Sharing Protocol" in readme
    assert b"csp_store.json" in readme
    assert b"`crafts/<craft_id>/` holds each Craft's publication index and immutable revision files." in readme
    assert b"csp_spec" not in readme
    assert b"https://craftsharingprotocol.org/" in readme
    assert backend.operations.update_store(store, raw, store_metadata_digest(raw)) == store_metadata_digest(raw)
    endpoint = "user/repos" if owner == "alice" else "orgs/acme/repos"
    create = [body for path, method, body in api.calls if path == endpoint and method == "POST"]
    parameters = {"name": "new-store", "auto_init": True}
    if owner == "alice":
        parameters["private"] = visibility == "private"
    else:
        parameters["visibility"] = visibility
    assert create == [parameters]
    endpoint = f"repos/{owner}/new-store"
    expected_settings = {
        "has_pull_requests": False,
        "has_issues": False,
        "has_wiki": False,
        "has_projects": False,
        "has_discussions": False,
    }
    if owner == "acme" and visibility in {"private", "internal"}:
        expected_settings["allow_forking"] = False
    assert (endpoint, "PATCH", expected_settings) in api.calls
    assert api.calls.index((endpoint, "PATCH", expected_settings)) < api.calls.index(
        (endpoint + "/topics", "PUT", {"names": ["csp-store"]})
    )
    assert api.request(endpoint)["allow_forking"] is expected_settings.get("allow_forking", True)
    assert backend.operations.create_store(store, raw, result.store_audience) == result


def test_create_does_not_initialize_when_github_ignores_a_setting(setup_backend: BackendSetup) -> None:
    """A host that silently ignores disabling pull requests cannot acknowledge creation."""
    api, backend = setup_backend
    request = api.request
    endpoint = "repos/alice/new-private-store"

    def ignore(path: str, method: str = "GET", body: dict | None = None) -> dict:
        if path == endpoint and method == "PATCH":
            assert body is not None
            body = {key: value for key, value in body.items() if key != "has_pull_requests"}
        return request(path, method, body)

    api.request = ignore
    with pytest.raises(UnavailableError, match="required store repository settings") as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))

    assert error.value.public_data()["backend"] == {
        "namespace": "github",
        "reason": "store_settings_mismatch",
        "metadata": {"repositoryCreated": True, "storeMetadataWritten": False, "hasPullRequests": "enabled"},
    }
    assert set(api.files("alice/new-private-store")) == {"README.md"}
    assert not any(path.endswith("/topics") for path, _, _ in api.calls)


@pytest.mark.parametrize("version", ["3.20", "3.20.0", "3.20.9"])
def test_create_succeeds_when_host_does_not_expose_pull_request_setting(version: str) -> None:
    """GHES before 3.21 omits has_pull_requests; absence is not enablement."""
    api = FakeGitHub()
    api.enterprise_version = version
    backend = BackendFactory().github(
        hosts=("enterprise.example",), apis={"enterprise.example": api}, cache_enabled=False
    )
    request = api.request
    patches: list[dict] = []

    def ghes(path: str, method: str = "GET", body: dict | None = None) -> dict:
        if method == "PATCH" and body is not None:
            patches.append(dict(body))
            body = {key: value for key, value in body.items() if key != "has_pull_requests"}
        result = request(path, method, body)
        result.pop("has_pull_requests", None)
        return result

    api.request = ghes
    store = StoreUri("csp+https://enterprise.example/alice/new-private-store")
    raw = metadata(store)
    result = backend.operations.create_store(store, raw, StoreAudience(scope="personal"))

    assert result.store_uri == store
    assert patches
    assert patches[0]["has_pull_requests"] is False
    assert backend.operations.resolve(store).store_metadata == raw
    api.calls.clear()
    assert backend.operations.create_store(store, raw, StoreAudience(scope="personal")) == result
    assert not any(method in {"PATCH", "PUT", "DELETE"} for _, method, _ in api.calls)


@pytest.mark.parametrize("version", [None, "3.21.0", "3.21", "4.0.0", "not-a-version"])
def test_create_rejects_absent_pull_request_setting_outside_old_ghes(version: str | None) -> None:
    """Only GHES before 3.21 may omit has_pull_requests; other hosts must report it disabled."""
    api = FakeGitHub()
    api.enterprise_version = version
    backend = BackendFactory().github(
        hosts=("enterprise.example",), apis={"enterprise.example": api}, cache_enabled=False
    )
    request = api.request

    def omit(path: str, method: str = "GET", body: dict | None = None) -> dict:
        if method == "PATCH" and body is not None:
            body = {key: value for key, value in body.items() if key != "has_pull_requests"}
        result = request(path, method, body)
        result.pop("has_pull_requests", None)
        return result

    api.request = omit
    store = StoreUri("csp+https://enterprise.example/alice/new-private-store")
    with pytest.raises(UnavailableError, match="required store repository settings"):
        backend.operations.create_store(store, metadata(store), StoreAudience(scope="personal"))

    assert not any(path.endswith("/topics") for path, _, _ in api.calls)


def test_create_rejects_enabled_pull_requests_on_old_ghes() -> None:
    """A reported enabled value is never accepted, even where absence would be."""
    api = FakeGitHub()
    api.enterprise_version = "3.20.9"
    backend = BackendFactory().github(
        hosts=("enterprise.example",), apis={"enterprise.example": api}, cache_enabled=False
    )
    request = api.request

    def ignore(path: str, method: str = "GET", body: dict | None = None) -> dict:
        if method == "PATCH" and body is not None:
            body = {key: value for key, value in body.items() if key != "has_pull_requests"}
        return request(path, method, body)

    api.request = ignore
    store = StoreUri("csp+https://enterprise.example/alice/new-private-store")
    with pytest.raises(UnavailableError, match="required store repository settings"):
        backend.operations.create_store(store, metadata(store), StoreAudience(scope="personal"))


def test_create_replay_rejects_absent_pull_request_setting_on_new_ghes() -> None:
    """A store created on old GHES is not replay-confirmed once the host reports 3.21."""
    api = FakeGitHub()
    api.enterprise_version = "3.20.9"
    backend = BackendFactory().github(
        hosts=("enterprise.example",), apis={"enterprise.example": api}, cache_enabled=False
    )
    request = api.request

    def omit(path: str, method: str = "GET", body: dict | None = None) -> dict:
        if method == "PATCH" and body is not None:
            body = {key: value for key, value in body.items() if key != "has_pull_requests"}
        result = request(path, method, body)
        result.pop("has_pull_requests", None)
        return result

    api.request = omit
    store = StoreUri("csp+https://enterprise.example/alice/new-private-store")
    raw = metadata(store)
    backend.operations.create_store(store, raw, StoreAudience(scope="personal"))
    api.enterprise_version = "3.21.0"
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(store, raw, StoreAudience(scope="personal"))
    assert error.value.code == "AlreadyExists"


def test_create_replay_requires_repository_settings(setup_backend: BackendSetup) -> None:
    """Replaying creation cannot acknowledge or change a store whose settings drifted."""
    api, backend = setup_backend
    audience = StoreAudience(scope="personal")
    backend.operations.create_store(STORE, metadata(), audience)
    api.repos["alice/new-private-store"]["settings"]["has_pull_requests"] = True
    api.calls.clear()

    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), audience)

    assert error.value.code == "AlreadyExists"
    assert api.repos["alice/new-private-store"]["settings"]["has_pull_requests"] is True
    assert not any(method in {"PATCH", "PUT", "DELETE"} for _, method, _ in api.calls)


def test_personal_private_creation_explicitly_sets_private(setup_backend: BackendSetup) -> None:
    """The personal creation API defaults to public and does not accept visibility."""
    api, backend = setup_backend
    backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))
    assert ("user/repos", "POST", {"name": "new-private-store", "private": True, "auto_init": True}) in api.calls


@pytest.mark.parametrize(
    ("host", "owner", "scope", "base_permission", "reason"),
    [
        ("github.com", "acme", "personal", "none", "personal_requires_individual_owner"),
        ("github.com", "alice", "shared", "none", "shared_requires_org_without_base_access"),
        ("github.com", "acme", "shared", "read", "shared_requires_org_without_base_access"),
        ("enterprise.example", "acme", "public", "none", "public_requires_github_com"),
    ],
)
def test_incompatible_creation_audience_names_parameter_and_reason(
    host: str, owner: str, scope: str, base_permission: str, reason: str
) -> None:
    """Report audience restrictions over RPC before writing to GitHub."""
    api = FakeGitHub()
    api.base_permission = base_permission
    backend = BackendFactory().github(hosts=(host,), apis={host: api}, cache_enabled=False)
    store = StoreUri(f"csp+https://{host}/{owner}/new-store")
    fields = json.loads(metadata(store))
    del fields["csp_spec"], fields["uri"]

    with pytest.raises(RpcError) as error:
        Dispatcher(backend).call(
            "stores/create", {"store_uri": str(store), "metadata": fields, "audience": {"scope": scope}}
        )

    assert error.value.code == INVALID_PARAMS
    assert error.value.data == {
        "reason": "invalid_value",
        "parameter": "/audience",
        "backend": {"namespace": "github", "reason": reason},
    }
    assert not any(method != "GET" for _, method, _ in api.calls)


def test_changed_organization_access_leaves_creation_unconfirmed(setup_backend: BackendSetup) -> None:
    """A creation acknowledgement must describe the observed readership."""
    api, backend = setup_backend
    store = StoreUri("csp+https://github.com/acme/new-store")
    original = api.request

    def broaden(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "orgs/acme/repos" and method == "POST":
            api.base_permission = "read"
        return response

    api.request = broaden
    with pytest.raises(UnavailableError):
        backend.operations.create_store(store, metadata(store), StoreAudience(scope="shared"))
    assert backend.operations.resolve(store).store_audience == StoreAudience(scope="organization")
    assert sum(endpoint == "orgs/acme/repos" for endpoint, _, _ in api.calls) == 1


def test_existing_non_store_is_never_adopted(setup_backend: BackendSetup) -> None:
    """An existing repository is rejected even if it contains no CSP metadata."""
    api, backend = setup_backend
    api.seed("alice/new-private-store", {"notes.txt": b"Existing work"})
    before = api.files("alice/new-private-store")
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))
    assert error.value.code == "AlreadyExists"
    assert not error.value.retryable
    assert api.files("alice/new-private-store") == before
    assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)


@pytest.mark.parametrize("state", ["missing", "empty", "valid", "invalid", "unknown"])
def test_occupied_store_creation_error(setup_backend: BackendSetup, state: str) -> None:
    """Distinguish observed repository state without writing to the occupied location."""
    api, backend = setup_backend
    files = {} if state == "empty" else {"notes.txt": b"Existing work"}
    if state in {"valid", "invalid"}:
        files[".csp_store/csp_store.json"] = metadata() if state == "valid" else b"{}"
    api.seed("alice/new-private-store", files)
    request = api.request

    def inspect(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(endpoint, method, body)
        if endpoint == "graphql" and state == "empty":
            assert body is not None
            assert "isEmpty" in body["query"]
            result["data"]["repository"].update(isEmpty=True, defaultBranchRef=None)
        if "/git/trees/" in endpoint and state == "unknown":
            result["truncated"] = True
        return result

    api.request = inspect
    fields = json.loads(metadata())
    del fields["csp_spec"], fields["uri"]
    fields["description"] = "Different requested description"
    reply = dispatch_line(
        Dispatcher(backend),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "stores/create",
                "params": {"store_uri": str(STORE), "metadata": fields, "audience": {"scope": "personal"}},
            }
        ).encode(),
    )
    error: dict = {"code": 1002, "message": "already-exists"}
    if state in {"missing", "empty"}:
        error["data"] = {"backend": {"namespace": "github", "reason": "repository_without_store"}}
    elif state == "valid":
        error["data"] = {"resource": {"kind": "store"}}
    assert reply == {"jsonrpc": "2.0", "id": 4, "error": error}
    assert api.files("alice/new-private-store") == files
    assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)


def test_personal_internal_creation_is_refused(setup_backend: BackendSetup) -> None:
    """Internal visibility requires an enterprise organization."""
    api, backend = setup_backend
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="organization"))
    assert error.value.code == "PermissionDenied"
    assert "alice/new-private-store" not in api.repos
    assert not any(method != "GET" for _, method, _ in api.calls)


def test_wrong_owner_and_invalid_metadata_do_not_create(setup_backend: BackendSetup) -> None:
    """Validate namespace ownership and bytes before creating a repository."""
    api, backend = setup_backend
    other = StoreUri("csp+https://github.com/bob/new-private-store")
    with pytest.raises(OperationError) as denied:
        backend.operations.create_store(other, metadata(other), StoreAudience(scope="personal"))
    assert denied.value.code == "PermissionDenied"
    with pytest.raises(OperationError) as invalid:
        backend.operations.create_store(STORE, b"{}", StoreAudience(scope="personal"))
    assert invalid.value.code == "InvalidSubmission"
    assert not any(method != "GET" for _, method, _ in api.calls)


def test_partial_initialization_is_retryable_and_never_repeated(setup_backend: BackendSetup) -> None:
    """A created repository remains private after an unconfirmed initialization commit."""
    api, backend = setup_backend
    api.uncertain = True
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    api.uncertain = False
    assert backend.operations.resolve(STORE).store_audience.scope == "personal"
    assert backend.operations.resolve(STORE).store_metadata == metadata()
    head = api.repos["alice/new-private-store"]["head"]
    assert backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal")) == StoreCreateResult(
        store_uri=STORE,
        browser_url="https://github.com/alice/new-private-store",
        store_metadata_digest=store_metadata_digest(metadata()),
        store_audience=StoreAudience(scope="personal"),
    )
    assert api.repos["alice/new-private-store"]["head"] == head
    assert sum(endpoint == "user/repos" for endpoint, _, _ in api.calls) == 1
    with pytest.raises(OperationError) as changed:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="shared"))
    assert changed.value.code == "AlreadyExists"
    assert not changed.value.retryable


@pytest.mark.parametrize("race", [False, True])
def test_confirmed_creation_validation_failure(setup_backend: BackendSetup, *, race: bool) -> None:
    """Distinguish name races from validation failures without adopting a resource."""
    api, backend = setup_backend
    original = api.request

    def reject(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if endpoint == "user/repos":
            api.calls.append((endpoint, method, body))
            if race:
                api.seed("alice/new-private-store", {"notes.txt": b"Other writer"})
            raise InvalidSubmissionError("HTTP 422")
        return original(endpoint, method, body)

    api.request = reject
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))
    assert error.value.code == ("AlreadyExists" if race else "InvalidSubmission")
    assert not error.value.retryable
    if race:
        assert error.value.details.backend is not None
        assert error.value.details.backend.reason == "repository_without_store"
        assert api.files("alice/new-private-store") == {"notes.txt": b"Other writer"}
    else:
        assert "alice/new-private-store" not in api.repos
    assert not any(method in {"PATCH", "PUT"} for _, method, _ in api.calls)


@pytest.mark.parametrize("transport", ["gh", "http"])
@pytest.mark.parametrize("endpoint", ["user/repos", "orgs/acme/repos"])
@pytest.mark.parametrize("failure", ["timeout", "invalid-response", "empty-response", "server-error"])
def test_github_creation_uncertainty(
    monkeypatch: pytest.MonkeyPatch, failure: str, endpoint: str, transport: str
) -> None:
    """Both transports treat repository creation as authoritative, unlike immutable staging."""
    raw = b"" if failure == "empty-response" else b"invalid"
    status = 500 if failure == "server-error" else 201

    def run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
        if failure == "timeout":
            raise subprocess.TimeoutExpired("gh", 1)
        return subprocess.CompletedProcess([], 1 if failure == "server-error" else 0, raw, b"HTTP 500")

    def handle(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("request interrupted", request=request)
        return httpx.Response(status, content=raw)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(GhApi, "_saved_token", lambda _self: "saved-example-credential")
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = (
            GhApi("github.com", "/trusted/gh", {})
            if transport == "gh"
            else HttpApi("github.com", "/trusted/gh", {}, client)
        )
        with pytest.raises(OperationError) as error:
            api.request(endpoint, "POST", {"visibility": "public"})
    assert error.value.code == "Unavailable"
    assert error.value.retryable


def test_organization_policy_is_authoritative(setup_backend: BackendSetup) -> None:
    """Valid curator metadata grants no authority to create organization repositories."""
    api, backend = setup_backend
    api.organizations["acme"] = False
    store = StoreUri("csp+https://github.com/acme/store")
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(store, metadata(store), StoreAudience(scope="public"))
    assert error.value.code == "PermissionDenied"
    assert not error.value.retryable
    assert "acme/store" not in api.repos


@pytest.mark.parametrize("failure", ["visibility", "admin"])
def test_created_organization_must_match_request(setup_backend: BackendSetup, failure: str) -> None:
    """Unexpected visibility or missing administrator authority cannot acknowledge success."""
    api, backend = setup_backend
    original = api.request
    store = StoreUri("csp+https://github.com/acme/store")

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = original(endpoint, method, body)
        if endpoint == "orgs/acme/repos" and method == "POST":
            if failure == "visibility":
                api.repos["acme/store"]["visibility"] = result["visibility"] = "public"
            else:
                api.repos["acme/store"]["admin"] = False
        return result

    api.request = request
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(store, metadata(store), StoreAudience(scope="organization"))
    assert error.value.code == "Unavailable"
    assert ".csp_store/csp_store.json" not in api.files("acme/store")
    assert sum(endpoint == "orgs/acme/repos" for endpoint, _, _ in api.calls) == 1


@pytest.mark.parametrize("transport", ["gh", "http"])
@pytest.mark.parametrize("endpoint", ["user/repos", "orgs/acme/repos"])
@pytest.mark.parametrize(
    ("status", "code"),
    [(403, "PermissionDenied"), (404, "PermissionDenied"), (422, "InvalidSubmission"), (409, "AlreadyExists")],
)
def test_github_creation_rejection(
    monkeypatch: pytest.MonkeyPatch, status: int, code: str, endpoint: str, transport: str
) -> None:
    """Confirmed host policy and validation rejections are safe to report as not applied."""
    monkeypatch.setattr(
        subprocess, "run", lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, b"", f"HTTP {status}".encode())
    )
    monkeypatch.setattr(GhApi, "_saved_token", lambda _self: "saved-example-credential")
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(status, content=b"{}"))) as client:
        api = (
            GhApi("enterprise.example", "/trusted/gh", {})
            if transport == "gh"
            else HttpApi("enterprise.example", "/trusted/gh", {}, client)
        )
        with pytest.raises(OperationError) as error:
            api.request(endpoint, "POST", {"visibility": "internal"})
    assert error.value.code == code
    assert not error.value.retryable


@pytest.mark.parametrize("stage", ["repository", "topics", "staging", "conflict"])
def test_failed_initialization_preserves_repository(setup_backend: BackendSetup, stage: str) -> None:
    """Once creation succeeds, later failures never imply rollback or automatic recreation."""
    api, backend = setup_backend
    original = api.request

    def fail(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if stage == "repository" and endpoint == "user/repos":
            original(endpoint, method, body)
            raise UnavailableError("repository creation response was lost")
        if stage == "topics" and endpoint.endswith("/topics"):
            raise PermissionDeniedError("topic policy rejected the update")
        if stage == "staging" and endpoint.endswith("/git/trees"):
            raise UnavailableError("immutable staging failed")
        if stage == "conflict" and method == "PATCH" and "/git/refs/" in endpoint:
            raise RefUpdateRejectedError("another writer changed the branch")
        return original(endpoint, method, body)

    api.request = fail
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))
    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert "alice/new-private-store" in api.repos
    assert ".csp_store/csp_store.json" not in api.files("alice/new-private-store")
    assert sum(endpoint == "user/repos" for endpoint, _, _ in api.calls) == 1
    assert not any(method == "DELETE" for _, method, _ in api.calls)


@pytest.mark.parametrize("path", [".csp_store", ".csp_store/csp_store.json"])
def test_concurrent_csp_initialization_is_never_overwritten(setup_backend: BackendSetup, path: str) -> None:
    """A new resource does not authorize overwriting another writer's CSP state."""
    api, backend = setup_backend
    original = api.request

    def race(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = original(endpoint, method, body)
        if endpoint == "user/repos":
            api.seed("alice/new-private-store", {path: b"other writer"})
        return result

    api.request = race
    with pytest.raises(OperationError) as error:
        backend.operations.create_store(STORE, metadata(), StoreAudience(scope="personal"))
    assert error.value.code == "Unavailable"
    assert api.files("alice/new-private-store")[path] == b"other writer"
    assert not any(method == "PATCH" and "/git/refs/" in endpoint for endpoint, method, _ in api.calls)


def test_creation_pins_caller_and_accepts_address_alias(setup_backend: BackendSetup) -> None:
    """A saved-login change cannot redirect an in-flight personal creation to another owner."""
    api, backend = setup_backend
    original = api.request
    store = StoreUri("csp+https://github.com/Alice/New-Store")
    canonical = StoreUri("csp+https://github.com/alice/new-store")
    raw = metadata(store)

    def switch(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if endpoint == "user/repos":
            api.actor = "other-account"
        return original(endpoint, method, body)

    api.request = switch
    assert backend.operations.create_store(store, raw, StoreAudience(scope="personal")) == StoreCreateResult(
        store_uri=canonical,
        browser_url="https://github.com/alice/new-store",
        store_metadata_digest=store_metadata_digest(metadata(canonical)),
        store_audience=StoreAudience(scope="personal"),
    )
    assert json.loads(api.files("alice/new-store")[".csp_store/csp_store.json"]) == json.loads(metadata(canonical))
    assert api.actor == "other-account"
    assert "other-account/new-store" not in api.repos


def test_public_creation_requires_a_verified_public_host() -> None:
    """An instance-local public flag cannot establish anonymous public access."""
    api = FakeGitHub()
    backend = BackendFactory().github(hosts=("git.example.com",), apis={"git.example.com": api}, cache_enabled=False)
    store = StoreUri("csp+https://git.example.com/alice/store")
    with pytest.raises(InvalidParameterError) as raised:
        backend.operations.create_store(store, metadata(store), StoreAudience(scope="public"))
    assert not raised.value.retryable
    assert api.calls == []
