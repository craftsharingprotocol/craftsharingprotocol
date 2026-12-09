"""Search acquires a current catalog once and scans its authorized snapshot."""

import json
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, make_backend, revision_files, seed

from csp_backend_github.factory import BackendFactory
from csp_backend_github.store_reader import StoreReader

REQUESTS = [
    pytest.param(SearchRequest(stores=(STORE,)), id="browse"),
    pytest.param(SearchRequest(stores=(STORE,), craft_id=ID), id="craft-id"),
    pytest.param(SearchRequest(stores=(STORE,), query=SearchQuery("Bound"), target="metadata"), id="metadata"),
]
TWO_STORES = 2
UNAUTHENTICATED = 1010


@pytest.mark.parametrize("search_request", REQUESTS)
@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "restart"])
def test_catalog_search_uses_one_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, search_request: SearchRequest, *, restart: bool
) -> None:
    """Cold and warm searches read maintained summaries without materializing Crafts."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    if restart:
        roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    monkeypatch.setattr(StoreReader, "metadata", lambda *_args: pytest.fail("catalog rebuilt metadata"))
    api.calls.clear()

    result = roles.operations.search(search_request)

    assert [hit.craft.uri for hit in result.hits] == [URI]
    assert not result.errors
    assert [(path, method) for path, method, _ in api.calls] == [("graphql", "POST")]
    query = api.calls[0][2]["query"]
    assert "crafts_catalog.json" in query
    assert "CRAFT.md" not in query
    assert "text" not in query[query.index("... on Tree") :]


def test_multiple_stores_keep_global_limit(tmp_path: Path) -> None:
    """Each store contributes its current catalog to one globally bounded result."""
    api, roles = make_backend(tmp_path)
    other = StoreUri("csp+https://github.com/bob/store")
    seed(api, "bob/store")
    roles.operations.publish(URI, revision_files())
    roles.operations.publish(CraftUri(other, ID), revision_files())
    api.calls.clear()

    result = roles.operations.search(
        SearchRequest(stores=(STORE, other), query=SearchQuery("bound"), target="metadata", limit=1)
    )

    assert len(result.hits) == 1
    assert result.skipped
    assert not result.errors
    assert [path for path, _, _ in api.calls] == ["graphql"] * TWO_STORES


def test_craft_id_keeps_each_store_and_its_default_revision(tmp_path: Path) -> None:
    """A shared Craft ID retains both publications and intersects text and kind filters."""
    api, roles = make_backend(tmp_path)
    other = StoreUri("csp+https://github.com/bob/store")
    other_uri = CraftUri(other, ID)
    seed(api, "bob/store")
    original = roles.operations.publish(URI, revision_files())
    changed = roles.operations.publish(other_uri, revision_files(name="other-default"))
    roles.operations.publish(CraftUri(other, OTHER_ID), revision_files(name="unrelated", identity=OTHER_ID))

    result = roles.operations.search(
        SearchRequest(stores=(STORE, other), craft_id=ID, query=SearchQuery("bound"), kind="procedure")
    )

    assert not result.errors
    assert not result.skipped
    assert [(hit.craft.uri, hit.craft.default_revision_digest) for hit in result.hits] == [
        (URI, original.index.default_revision_digest),
        (other_uri, changed.index.default_revision_digest),
    ]


@pytest.mark.parametrize("search_request", REQUESTS)
@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "restart"])
def test_unchanged_catalog_requires_only_freshness(
    tmp_path: Path, search_request: SearchRequest, *, restart: bool
) -> None:
    """Verified catalogs survive restarts without another catalog download."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    expected = roles.operations.search(search_request)
    if restart:
        roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()

    assert roles.operations.search(search_request) == expected
    assert [path for path, _, _ in api.calls] == ["graphql"]
    assert "file(" not in api.calls[0][2]["query"]
    assert "entries" not in api.calls[0][2]["query"]


@pytest.mark.parametrize("damage", ["hint", "metadata", "membership", "catalog", "missing-catalog"])
def test_unusable_persistent_catalog_keeps_cold_one_request_path(tmp_path: Path, damage: str) -> None:
    """Missing or malformed local projections are reacquired from the current store."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,))
    expected = roles.operations.search(request)
    root = tmp_path / "snapshots/github.com/alice/store"
    hint = root / "state.json"
    catalog = root / json.loads(hint.read_bytes())["key"]["tree"] / ".csp_store/crafts_catalog.json"
    if damage == "hint":
        hint.write_text("{}")
    elif damage in {"metadata", "membership"}:
        state = json.loads(hint.read_bytes())
        state["metadata" if damage == "metadata" else "entries"] = "{}" if damage == "metadata" else {}
        hint.write_text(json.dumps(state))
    elif damage == "catalog":
        catalog.write_text("{}")
    else:
        catalog.unlink()
    roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()

    assert roles.operations.search(request) == expected
    assert [path for path, _, _ in api.calls] == ["graphql"]
    assert "crafts_catalog.json" in api.calls[0][2]["query"]


def test_changed_catalog_fetch_is_pinned_to_freshness_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A branch move between requests cannot mix catalog and snapshot commits."""
    api, roles = make_backend(tmp_path)
    first = revision_files()
    publication = roles.operations.publish(URI, first)
    old_head = api.repos["alice/store"]["head"]
    request = SearchRequest(stores=(STORE,))
    roles.operations.search(request)
    writer = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
    writer.operations.update(URI, revision_files("current-name", prior=first), publication.index.digest)
    selected = api.repos["alice/store"]["head"]
    original = api.request

    def request_with_branch_move(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if endpoint == "graphql" and body["variables"].get("commit"):
            api.repos["alice/store"]["head"] = old_head
        return original(endpoint, method, body)

    monkeypatch.setattr(api, "request", request_with_branch_move)
    api.calls.clear()
    result = roles.operations.search(request)

    assert not result.errors
    assert [hit.craft.name for hit in result.hits] == ["current-name"]
    assert len(api.calls) == TWO_STORES
    assert api.calls[1][2]["variables"]["commit"] == selected


@pytest.mark.parametrize("damage", ["commit", "tree", "repository", "missing-data", "query-error"])
def test_failed_catalog_refresh_never_returns_cached_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """A failed immutable read cannot release an older catalog after the head changes."""
    api, roles = make_backend(tmp_path)
    first = roles.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,))
    roles.operations.search(request)
    writer = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
    writer.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    original = api.request

    def malformed(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = original(endpoint, method, body)
        if endpoint == "graphql" and body["variables"].get("commit"):
            info = response["data"]["repository"]
            if damage == "commit":
                info["object"]["oid"] = "0" * 40
            elif damage == "tree":
                info["object"]["tree"] = {"oid": "0" * 40}
            elif damage == "repository":
                response["data"]["repository"] = None
            elif damage == "missing-data":
                response["data"] = None
            else:
                response["errors"] = [{"type": "FORBIDDEN"}]
        return response

    monkeypatch.setattr(api, "request", malformed)
    api.calls.clear()
    result = roles.operations.search(request)
    assert not result.hits
    assert len(result.errors) == 1
    assert [path for path, _, _ in api.calls] == ["graphql", "graphql"]


def test_metadata_search_does_not_warm_payloads(tmp_path: Path) -> None:
    """Content is acquired only after an explicit content request."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    roles.operations.search(SearchRequest(stores=(STORE,)))
    api.calls.clear()

    result = roles.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("Support"), target="content"))

    assert result.hits
    assert any("/git/blobs/" in path for path, _, _ in api.calls)
    assert not any(path in {"user", "repos/alice/store"} for path, _, _ in api.calls)
    api.calls.clear()
    assert roles.operations.search(SearchRequest(stores=(STORE,))).hits
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_changed_head_reads_current_lifecycle(tmp_path: Path) -> None:
    """A fresh catalog cannot return a revision revoked by another client."""
    api, roles = make_backend(tmp_path)
    first = roles.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,))
    assert roles.operations.search(request).hits
    writer = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
    writer.operations.revoke(CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), first.index.digest)
    api.calls.clear()

    result = roles.operations.search(request)

    assert not result.hits
    assert not result.errors
    assert [path for path, _, _ in api.calls] == ["graphql", "graphql"]
    assert "crafts_catalog.json" not in api.calls[0][2]["query"]
    assert "viewer" not in api.calls[1][2]["query"]
    assert api.calls[1][2]["variables"]["commit"] == api.repos["alice/store"]["head"]


@pytest.mark.parametrize("change", ["access", "visibility", "caller"])
def test_snapshot_is_authorized_before_local_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    """Local matching needs no second network authorization; credentials remain pinned."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    read_catalog = StoreReader.search_catalog

    def changed(*args: object, **kwargs: object) -> object:
        result = read_catalog(*args, **kwargs)
        if change == "access":
            api.repos["alice/store"]["read"] = False
        elif change == "visibility":
            api.repos["alice/store"]["visibility"] = "public"
        else:
            api.actor = "bob"
        return result

    monkeypatch.setattr(StoreReader, "search_catalog", changed)
    api.calls.clear()
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="metadata")
    if change == "caller":
        with pytest.raises(OperationError) as error:
            roles.operations.search(request)
        assert error.value.code == "Unauthenticated"
        assert error.value.reason == "authentication_changed"
    else:
        result = roles.operations.search(request)
        assert result.hits
        assert not result.errors
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_new_caller_acquires_own_snapshot(tmp_path: Path) -> None:
    """A later request under a new account reads its own authorized current state."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    request = SearchRequest(stores=(STORE,))
    expected = roles.operations.search(request)
    api.actor = "bob"
    api.calls.clear()

    assert roles.operations.search(request) == expected
    assert [path for path, _, _ in api.calls] == ["graphql", "graphql"]


def test_account_switch_during_cached_search_fails_rpc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller change inside the operation must not be treated as an old hint."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    roles.operations.search(SearchRequest(stores=(STORE,)))
    catalog = StoreReader.search_catalog

    def switched(*args: object, **kwargs: object) -> object:
        entries = catalog(*args, **kwargs)
        api.actor = "bob"
        return entries

    monkeypatch.setattr(StoreReader, "search_catalog", switched)
    response = dispatch_line(
        Dispatcher(roles),
        json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "crafts/search", "params": {"store_uris": [str(STORE)]}}
        ).encode(),
    )

    assert "result" not in response
    assert response["error"]["code"] == UNAUTHENTICATED
    assert response["error"]["data"]["reason"] == "authentication_changed"


@pytest.mark.parametrize("partial_error", [False, True], ids=["null-repository", "typed-error"])
def test_failed_store_keeps_other_store_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, partial_error: bool
) -> None:
    """A denied repository cannot erase another store's verified matches."""
    api, roles = make_backend(tmp_path)
    other = StoreUri("csp+https://github.com/bob/store")
    seed(api, "bob/store")
    roles.operations.publish(URI, revision_files())
    roles.operations.publish(CraftUri(other, ID), revision_files())
    api.repos["bob/store"]["read"] = False
    host_request = api.request

    def denied(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = host_request(endpoint, method, body)
        if partial_error and endpoint == "graphql" and body["variables"]["owner"] == "bob":
            response["errors"] = [{"type": "FORBIDDEN", "path": ["repository"]}]
        return response

    monkeypatch.setattr(api, "request", denied)
    api.calls.clear()
    result = roles.operations.search(
        SearchRequest(stores=(STORE, other), query=SearchQuery("bound"), target="metadata")
    )

    assert [hit.craft.uri for hit in result.hits] == [URI]
    assert len(result.errors) == 1
    assert result.errors[0].store == other
    assert [path for path, _, _ in api.calls] == ["graphql"] * TWO_STORES


@pytest.mark.parametrize("damage", ["missing-viewer", "missing-repository", "invalid-permission", "query-error"])
def test_malformed_snapshot_never_returns_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    """An incomplete authorized snapshot cannot release cached search results."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    roles.operations.search(SearchRequest(stores=(STORE,)))
    host_request = api.request

    def malformed(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        response = host_request(endpoint, method, body)
        if damage == "missing-viewer":
            response["data"].pop("viewer")
        elif damage == "missing-repository":
            response["data"].pop("repository")
        elif damage == "invalid-permission":
            response["data"]["repository"]["viewerPermission"] = None
        else:
            response["errors"] = [{"type": "FORBIDDEN"}]
        return response

    monkeypatch.setattr(api, "request", malformed)
    api.calls.clear()
    result = roles.operations.search(SearchRequest(stores=(STORE,)))
    assert not result.hits
    assert result.errors
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_lost_access_never_downloads_content(tmp_path: Path) -> None:
    """An unauthorized request fails before retrieving any immutable bytes."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    roles.operations.search(SearchRequest(stores=(STORE,)))
    api.repos["alice/store"]["read"] = False
    api.calls.clear()

    result = roles.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content"))

    assert not result.hits
    assert result.errors
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_missing_graphql_reports_store_failure_without_rest_requests(tmp_path: Path) -> None:
    """An unavailable snapshot query preserves per-store failure reporting."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    api.graphql_supported = False
    api.calls.clear()
    result = roles.operations.search(SearchRequest(stores=(STORE,)))
    assert not result.hits
    assert len(result.errors) == 1
    assert result.errors[0].code == "NotFound"
    assert [path for path, _, _ in api.calls] == ["graphql"]


@pytest.mark.parametrize("failure", ["NotFound", "Unavailable"])
def test_required_rest_tree_failure_stops_content_search(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A required tree read cannot switch to another acquisition path."""
    api, roles = setup_backend
    roles.operations.publish(URI, revision_files())
    commit = api.commits[api.repos["alice/store"]["head"]]
    tree = f"repos/alice/store/git/trees/{commit['tree']['sha']}?recursive=1"
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if endpoint == tree:
            api.calls.append((endpoint, method, body))
            raise OperationError.from_code(failure, "tree unavailable")
        return original(endpoint, method, body)

    monkeypatch.setattr(api, "request", request)
    api.calls.clear()
    result = roles.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content"))
    assert not result.hits
    assert len(result.errors) == 1
    assert result.errors[0].code == ("InvalidStoredData" if failure == "NotFound" else "Unavailable")
    assert [path for path, _, _ in api.calls] == ["graphql", tree]


def test_default_scope_still_searches_stores(tmp_path: Path) -> None:
    """A cached explicit scope does not become an implicit subscription roster."""
    api, roles = make_backend(tmp_path)
    roles.operations.publish(URI, revision_files())
    roles.operations.search(SearchRequest(stores=(STORE,)))
    api.search_stores = []
    api.calls.clear()

    assert not roles.operations.search(SearchRequest()).hits
    assert any(path.startswith("search/code") for path, _, _ in api.calls)


def test_catalog_search_runs_through_rpc_dispatch(setup_backend: BackendSetup) -> None:
    """The RPC binding preserves the cold one-request path with caching disabled."""
    api, roles = setup_backend
    roles.operations.publish(URI, revision_files())
    api.calls.clear()
    response = dispatch_line(
        Dispatcher(roles),
        json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "crafts/search", "params": {"store_uris": [str(STORE)]}}
        ).encode(),
    )

    assert response["result"]["hits"]
    assert [path for path, _, _ in api.calls] == ["graphql"]
