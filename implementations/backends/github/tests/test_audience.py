"""Readership, inherited grants and incomplete GitHub access inspection."""

import pytest
from csp_sdk.errors import OperationError, PermissionDeniedError, UnavailableError
from helpers import STORE, BackendSetup


def test_personal_and_shared_use_a_two_account_probe(setup_backend: BackendSetup) -> None:
    """Personal repositories require at most two accounts to establish sharing."""
    api, backend = setup_backend
    first = backend.operations.resolve(STORE).store_audience
    assert first is not None
    assert first.model_dump() == {"scope": "personal"}
    probe = api.calls[-1][2]["variables"]
    assert {"count": probe["count"]} == {"count": 2}
    assert "permissionSources" not in api.calls[-1][2]["query"]
    api.repos["alice/store"]["collaborators"] = ["alice", *[f"user{i}" for i in range(1000)]]
    assert backend.operations.resolve(STORE).store_audience.scope == "shared"


@pytest.mark.parametrize(("visibility", "scope"), [("public", "public"), ("internal", "organization")])
def test_broad_scopes_need_no_additional_request(setup_backend: BackendSetup, visibility: str, scope: str) -> None:
    """Public and enterprise access reuse the metadata request."""
    api, backend = setup_backend
    api.repos["alice/store"]["visibility"] = visibility
    api.calls.clear()
    assert backend.operations.resolve(STORE).store_audience.scope == scope
    assert len(api.calls) == 1


def test_selected_groups_use_shared_scope_without_grant_sources(setup_backend: BackendSetup) -> None:
    """Selected groups use the same readership scope as selected people."""
    api, backend = setup_backend
    api.organizations["alice"] = True
    api.repos["alice/store"]["teams"] = ["platform"]
    api.repos["alice/store"]["collaborators"] = ["alice", "member"]
    assert backend.operations.resolve(STORE).store_audience.scope == "shared"
    assert [path for path, _, _ in api.calls] == ["graphql", "orgs/alice", "graphql"]


def test_base_access_establishes_organization_scope(setup_backend: BackendSetup) -> None:
    """Organization base access establishes company readership."""
    api, backend = setup_backend
    api.organizations["alice"] = True
    api.base_permission = "read"
    api.repos["alice/store"]["collaborators"] = ["alice", "member"]
    assert backend.operations.resolve(STORE).store_audience.scope == "organization"
    assert api.calls[-1][2]["variables"]["count"] == 1
    assert "permissionSources" not in api.calls[-1][2]["query"]
    assert "node { login }" not in api.calls[-1][2]["query"]
    api.repos["alice/store"]["outside_count"] = 1
    assert backend.operations.resolve(STORE).store_audience is None


def test_nonadmin_cannot_infer_shared_scope_from_private_repository(setup_backend: BackendSetup) -> None:
    """Insufficient permission cannot establish a narrow scope for a private organization repository."""
    api, backend = setup_backend
    api.organizations["alice"] = False
    assert backend.operations.resolve(STORE).store_audience is None
    assert [path for path, _, _ in api.calls] == ["graphql", "orgs/alice", "graphql"]


def test_large_shared_stores_need_no_grant_enumeration(setup_backend: BackendSetup) -> None:
    """Selected readership does not depend on the size of its member list."""
    api, backend = setup_backend
    api.organizations["alice"] = True
    api.repos["alice/store"]["collaborators"] = [f"user{i}" for i in range(101)]
    assert backend.operations.resolve(STORE).store_audience.scope == "shared"
    assert "permissionSources" not in api.calls[-1][2]["query"]
    assert "edges" not in api.calls[-1][2]["query"]


@pytest.mark.parametrize("failure", [PermissionDeniedError, UnavailableError])
def test_inspection_denial_is_distinct_from_failure(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, failure: type[OperationError]
) -> None:
    """Permission limits are reported; failed network checks propagate as failures."""
    api, backend = setup_backend
    request = api.request

    def inspect(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if body and body.get("query", "").startswith("query CspStoreAudience("):
            raise failure("inspection unavailable")
        return request(endpoint, method, body)

    monkeypatch.setattr(api, "request", inspect)
    if failure is UnavailableError:
        with pytest.raises(UnavailableError):
            backend.operations.resolve(STORE)
    else:
        audience = backend.operations.resolve(STORE).store_audience
        assert audience is None


def test_direct_organization_grants_are_shared(setup_backend: BackendSetup) -> None:
    """Private organization stores without base access have selected readership."""
    api, backend = setup_backend
    api.organizations["alice"] = True
    api.repos["alice/store"]["collaborators"] = ["alice", "member"]
    assert backend.operations.resolve(STORE).store_audience.scope == "shared"
    assert "node { login }" not in api.calls[-1][2]["query"]


@pytest.mark.parametrize("fault", ["edges", "page", "login", "outside"])
def test_malformed_inspection_fails_resolution(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Malformed permission observations cannot become missing or narrow scopes."""
    api, backend = setup_backend
    if fault == "outside":
        api.organizations["alice"] = True
    if fault == "outside":
        api.base_permission = "read"
    api.repos["alice/store"]["collaborators"] = ["alice", "member"]
    request = api.request

    def inspect(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(endpoint, method, body)
        if body and body.get("query", "").startswith("query CspStoreAudience("):
            info = result["data"]["repository"]
            if fault == "outside":
                info["outside"]["totalCount"] = "0"
            elif fault == "edges":
                info["collaborators"]["edges"] = {}
            elif fault == "page":
                info["collaborators"]["pageInfo"] = {}
            elif fault == "login":
                info["collaborators"]["edges"][0]["node"]["login"] = None
            else:
                info["collaborators"]["edges"][1]["permissionSources"] = [None]
        return result

    monkeypatch.setattr(api, "request", inspect)
    with pytest.raises(UnavailableError):
        backend.operations.resolve(STORE)
