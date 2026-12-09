"""Bound candidate reuse without preserving repository access."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from csp_sdk.backend import MetadataMatch, SearchRequest, StoreSearchQuery, StoreSearchRequest
from csp_sdk.errors import BackendDetail, NotFoundError, OperationError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc.dispatch import INVALID_PARAMS, Dispatcher, RpcError
from csp_sdk.toolbox.cache import ProjectionCache
from helpers import STORE, URI, BackendSetup, make_backend, revision_files, seed

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import Repository
from csp_backend_github.search import GitHubStoreSearch
from csp_backend_github.testing.fake_github import FakeGitHub

UNAVAILABLE = 1009


def store_search(api: FakeGitHub, clock: list[float], **bounds: int) -> GitHubStoreSearch:
    """Compose store search with a controlled clock and ordinary SDK cache bounds."""
    return GitHubStoreSearch(
        Repository(api, GitHubAddressing("github.com")), ProjectionCache(**bounds), lambda: clock[0]
    )


def test_cache_hits_make_no_api_calls_and_expire_after_one_minute(setup_backend: BackendSetup) -> None:
    """Cache hits need no host requests, and reads do not extend the one-minute window."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    clock = [0.0]
    target = store_search(api, clock)
    assert target.store_uris() == (STORE,)
    seed(api, "alice/new")
    api.search_stores.append("alice/new")

    clock[0] = 59.0
    assert target.store_uris() == (STORE,)
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code"]

    clock[0] = 60.0
    assert set(target.store_uris()) == {STORE, StoreUri("csp+https://github.com/alice/new")}
    assert api.calls[-1][0].startswith("search/code?")


def test_query_results_do_not_share_browse_or_other_query_caches(setup_backend: BackendSetup) -> None:
    """Cache identity includes the submitted text as well as the listing scope."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    target = store_search(api, [0.0])
    api.calls.clear()
    requests = [(None, (STORE,)), (StoreSearchQuery("testing"), (STORE,)), (StoreSearchQuery("missing"), ())]
    for _ in range(2):
        for query, expected in requests:
            assert target.store_uris(query=query) == expected
    assert len(api.calls) == len(requests)


def test_evidence_is_cached_and_counted_in_cache_bounds(setup_backend: BackendSetup) -> None:
    """Evidence survives reuse and cannot exceed the cache byte budget."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    request = StoreSearchRequest(query=StoreSearchQuery("testing"))
    target = store_search(api, [0.0])
    first = target.search_stores(request)
    api.calls.clear()
    assert target.search_stores(request) == first
    assert first[0].match == MetadataMatch("description", "Testing")
    assert api.calls == []

    bounded = store_search(api, [0.0], max_bytes=len(str(STORE).encode()))
    assert bounded.search_stores(request) == first
    assert bounded.search_stores(request) == first
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code", "search/code"]


@pytest.mark.parametrize("change", ["access", "metadata"])
def test_removed_candidates_remain_listed_only_until_expiry(setup_backend: BackendSetup, change: str) -> None:
    """Cached candidates can be stale, but expiry refreshes current access and files."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    clock = [0.0]
    target = store_search(api, clock)
    assert target.store_uris() == (STORE,)
    if change == "access":
        api.repos["alice/store"]["read"] = False
    else:
        api.seed("alice/store", {})

    api.calls.clear()
    assert target.store_uris() == (STORE,)
    assert api.calls == []
    clock[0] = 60.0
    assert target.store_uris() == ()
    assert api.calls[-1][0].startswith("search/code?")


def test_credentials_and_owners_are_isolated(setup_backend: BackendSetup) -> None:
    """A different credential or owner cannot reuse another search scope."""
    api, _ = setup_backend
    seed(api, "bob/store")
    api.search_stores = ["alice/store", "bob/store"]
    target = store_search(api, [0.0])
    assert target.store_uris(owner="alice") == (STORE,)
    assert target.store_uris(owner="bob") == (StoreUri("csp+https://github.com/bob/store"),)
    api.actor = "bob"
    assert target.store_uris(owner="alice") == (STORE,)
    assert all(endpoint.startswith("search/code?") for endpoint, _, _ in api.calls)
    api.actor = "alice"
    api.calls.clear()
    assert target.store_uris(owner="alice") == (STORE,)
    assert api.calls == []


def test_registered_hosts_do_not_share_cached_listings(setup_backend: BackendSetup) -> None:
    """A shared cache cannot substitute a listing from another registered host."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    cache = ProjectionCache()
    first = GitHubStoreSearch(Repository(api, GitHubAddressing("github.com")), cache, lambda: 0.0)
    other = GitHubStoreSearch(Repository(api, GitHubAddressing("code.example.com")), cache, lambda: 0.0)
    assert first.store_uris() == (STORE,)
    assert other.store_uris() == (StoreUri("csp+https://code.example.com/alice/store"),)
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code", "search/code"]


def test_prefix_and_limit_share_owner_search(setup_backend: BackendSetup) -> None:
    """Filters apply after reuse, so changing a limit does not repeat code search."""
    api, _ = setup_backend
    seed(api, "alice/another")
    api.search_stores = ["alice/store", "alice/another"]
    target = store_search(api, [0.0])
    assert tuple(
        hit.store_uri for hit in target.search_stores(StoreSearchRequest(1, "csp+https://github.com/alice/"))
    ) == (StoreUri("csp+https://github.com/alice/another"),)
    assert tuple(
        hit.store_uri for hit in target.search_stores(StoreSearchRequest(2, "csp+https://github.com/alice/st"))
    ) == (STORE,)
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code"]


@pytest.mark.parametrize("enabled", [True, False])
def test_factory_respects_cache_setting(setup_backend: BackendSetup, tmp_path: Path, *, enabled: bool) -> None:
    """The application composition enables candidate reuse only when requested."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    backend = BackendFactory().github(apis={"github.com": api}, cache_dir=tmp_path, cache_enabled=enabled)
    for _ in range(2):
        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == (STORE,)
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code"] * (1 if enabled else 2)


def test_unknown_credential_disables_reuse(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Custom transports must identify credentials before sharing cached candidates."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    monkeypatch.setattr(api, "credential_key", lambda: None)
    target = store_search(api, [0.0])
    assert target.store_uris() == target.store_uris() == (STORE,)
    assert all(endpoint.startswith("search/code?") for endpoint, _, _ in api.calls)


def test_empty_results_do_not_make_validation_requests(setup_backend: BackendSetup) -> None:
    """An empty cached list has no repository identities to authorize."""
    api, _ = setup_backend
    target = store_search(api, [0.0])
    assert target.store_uris() == target.store_uris() == ()
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code"]


def test_large_cached_listing_needs_no_graphql(setup_backend: BackendSetup) -> None:
    """Candidate reuse does not depend on GraphQL availability or repository count."""
    api, _ = setup_backend
    api.search_stores = [f"alice/store-{n}" for n in range(101)]
    for name in api.search_stores:
        seed(api, name)
    target = store_search(api, [0.0])
    cold = target.store_uris()
    api.calls.clear()
    assert target.store_uris() == cold
    assert api.calls == []


def test_account_switch_during_cache_hit_rejects_result(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached location cannot escape the operation's credential guard."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    target = store_search(api, [0.0])
    assert target.store_uris() == (STORE,)
    credential_key = api.credential_key

    def switch() -> str:
        credential = credential_key()
        api.actor = "bob"
        return credential

    monkeypatch.setattr(api, "credential_key", switch)
    api.calls.clear()
    with pytest.raises(OperationError) as error:
        target.store_uris()
    assert error.value.code == "Unauthenticated"
    assert api.calls == []


@pytest.mark.parametrize("operation", ["resolve", "fetch", "publish", "search"])
def test_cached_store_search_does_not_authorize_store_operations(tmp_path: Path, operation: str) -> None:
    """A stale store search candidate cannot authorize reads or writes after revocation."""
    api, backend = make_backend(tmp_path)
    api.search_stores = ["alice/store"]
    backend.operations.publish(URI, revision_files())
    assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == (STORE,)
    api.repos["alice/store"]["read"] = False
    api.calls.clear()
    assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == (STORE,)
    assert api.calls == []

    if operation == "search":
        result = backend.operations.search(SearchRequest())
        assert result.hits == ()
        assert result.errors[0].code == "NotFound"
    else:
        actions = {
            "resolve": lambda: backend.operations.resolve(STORE),
            "fetch": lambda: backend.operations.fetch(URI),
            "publish": lambda: backend.operations.publish(URI, revision_files()),
        }
        with pytest.raises(OperationError) as error:
            actions[operation]()
        assert error.value.code == "NotFound"


@pytest.mark.parametrize("bounds", [{"max_entries": 1}, {"max_bytes": 1}])
def test_cache_eviction_repeats_authorized_search(setup_backend: BackendSetup, bounds: dict) -> None:
    """Entry and byte budgets bound retained candidate lists."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    target = store_search(api, [0.0], **bounds)
    assert target.store_uris(owner="alice") == (STORE,)
    assert target.store_uris() == (STORE,)
    assert target.store_uris(owner="alice") == (STORE,)
    assert all(endpoint.startswith("search/code?") for endpoint, _, _ in api.calls)


def test_nested_matches_do_not_hide_later_root_match(setup_backend: BackendSetup) -> None:
    """Pagination counts search hits even when the exact root path rejects fixtures."""
    api, _ = setup_backend
    api.seed("alice/fixtures", {f"fixture-{n}/.csp_store/csp_store.json": b"{}" for n in range(100)})
    api.search_stores = ["alice/fixtures", "alice/store"]
    target = store_search(api, [0.0])
    assert target.store_uris() == (STORE,)
    assert ["page=1" in api.calls[0][0], "page=2" in api.calls[1][0]] == [True, True]


def test_failed_search_is_not_cached(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """A transient incomplete listing is retried instead of becoming an empty cache hit."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    target = store_search(api, [0.0])
    request = api.request
    monkeypatch.setattr(api, "request", lambda *_args: {"incomplete_results": True})
    with pytest.raises(OperationError):
        target.store_uris()
    monkeypatch.setattr(api, "request", request)
    assert target.store_uris() == (STORE,)
    assert api.calls[-1][0].startswith("search/code?")


def test_store_search_rejections_include_rpc_details(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Identify malformed owner namespaces and incomplete upstream candidate listings."""
    api, backend = setup_backend
    dispatcher = Dispatcher(backend)
    with pytest.raises(RpcError) as invalid:
        dispatcher.call("stores/search", {"store_uri_prefix": "csp+https://github.com/bad_owner/"})
    assert invalid.value.code == INVALID_PARAMS
    assert invalid.value.data == {
        "reason": "invalid_store_uri",
        "parameter": "/store_uri_prefix",
    }
    assert api.calls == []

    monkeypatch.setattr(api, "request", lambda *_args: {"incomplete_results": True})
    with pytest.raises(RpcError) as incomplete:
        dispatcher.call("stores/search", {})
    assert incomplete.value.code == UNAVAILABLE
    assert incomplete.value.data == {"backend": {"namespace": "github", "reason": "store_search_index_incomplete"}}


def test_absent_search_index_is_unavailable(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Store search names no resource, so an absent index stays within its declared errors."""
    api, _ = setup_backend

    def absent(*_args: object) -> dict:
        raise NotFoundError("GitHub API request failed")

    monkeypatch.setattr(api, "request", absent)
    with pytest.raises(OperationError) as error:
        store_search(api, [0.0]).store_uris()
    assert error.value.code == "Unavailable"
    assert error.value.backend == BackendDetail(namespace="github", reason="http_error", metadata={"httpStatus": 404})


def test_failed_expired_refresh_never_returns_old_listing(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refresh failure cannot extend a stale listing's lifetime."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    clock = [0.0]
    target = store_search(api, clock)
    assert target.store_uris() == (STORE,)
    clock[0] = 60.0
    request = api.request
    monkeypatch.setattr(api, "request", lambda *_args: {"incomplete_results": True})
    for _ in range(2):
        with pytest.raises(OperationError) as error:
            target.store_uris()
        assert error.value.code == "Unavailable"
    api.repos["alice/store"]["read"] = False
    monkeypatch.setattr(api, "request", request)
    assert target.store_uris() == ()


def test_concurrent_cold_queries_share_search(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Concurrent callers with the same credential share one authorized code search."""
    api, _ = setup_backend
    api.search_stores = ["alice/store"]
    target = store_search(api, [0.0])
    started, release = Event(), Event()
    request = api.request

    def blocked(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if endpoint.startswith("search/code?"):
            started.set()
            assert release.wait(5)
        return request(endpoint, method, body)

    monkeypatch.setattr(api, "request", blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(target.store_uris)
        assert started.wait(5)
        second = pool.submit(target.store_uris)
        release.set()
        assert first.result() == second.result() == (STORE,)
    assert [endpoint.split("?")[0] for endpoint, _, _ in api.calls] == ["search/code"]
