"""GitHub search over current catalogs with bounded evidence."""

import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from csp_sdk.backend import (
    LifecycleChange,
    LifecycleClear,
    MetadataMatch,
    SearchQuery,
    SearchRequest,
    StoreSearchQuery,
    StoreSearchRequest,
)
from csp_sdk.backend.search import ResultLimit
from csp_sdk.errors import OperationError
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from helpers import (
    ACTOR,
    ID,
    OTHER_ID,
    STORE,
    URI,
    BackendSetup,
    revision_files,
    seed,
    store_tree,
)

from csp_backend_github.factory import BackendFactory

INVALID_STORED_DATA = 1008


@pytest.mark.parametrize("alias", ["zebra/store", "Zebra/Store"])
def test_tied_search_order_uses_canonical_location_before_limit(setup_backend: BackendSetup, alias: str) -> None:
    """Caller spelling cannot change selection or canonical result addresses."""
    api, backend = setup_backend
    seed(api, "zebra/store")
    other = CraftUri(StoreUri("csp+https://github.com/zebra/store"), ID)
    backend.operations.publish(URI, revision_files())
    backend.operations.publish(other, revision_files())
    requested = StoreUri("csp+https://github.com/" + alias)
    for query in (None, SearchQuery("bound")):
        bounded = backend.operations.search(SearchRequest(stores=(requested, STORE), query=query, limit=1))
        assert tuple(hit.craft.uri for hit in bounded.hits) == (URI,)
        assert bounded.skipped == (ResultLimit(),)
        assert bounded.errors == ()
        complete = backend.operations.search(SearchRequest(stores=(requested, STORE), query=query))
        assert tuple(hit.craft.uri for hit in complete.hits) == (URI, other)
        assert complete.errors == ()


class TestStoreSearch:
    """Store search checks access without reading or trusting store contents."""

    @pytest.mark.parametrize(
        ("fragments", "expected"),
        [
            (
                [
                    {
                        "property": "content",
                        "fragment": '  "description": "Practical API resilience patterns.",\n  "tags": [',
                        "matches": [{"text": "resilience", "indices": [32, 42]}],
                    }
                ],
                MetadataMatch("description", "Practical API resilience patterns."),
            ),
            (
                [{"property": "content", "fragment": "continued API resilience with no complete member"}],
                MetadataMatch("metadata", "continued API resilience with no complete member"),
            ),
            ([{"property": "path", "fragment": ".csp_store/csp_store.json"}], None),
            ([], None),
        ],
    )
    def test_native_evidence_needs_no_additional_requests(
        self,
        setup_backend: BackendSetup,
        monkeypatch: pytest.MonkeyPatch,
        fragments: list,
        expected: MetadataMatch | None,
    ) -> None:
        """Native fragments preserve evidence while duplicate locations collapse."""
        api, backend = setup_backend
        requests = []

        def search(endpoint: str) -> dict:
            requests.append(endpoint)
            assert endpoint.startswith("search/code?")
            return {
                "total_count": 2,
                "items": [
                    {
                        "path": ".csp_store/csp_store.json",
                        "repository": {"full_name": "alice/store", "html_url": "https://github.com/Alice/Store"},
                        "text_matches": fragments,
                    },
                    {"path": ".csp_store/csp_store.json", "repository": {"full_name": "alice/store"}},
                ],
            }

        monkeypatch.setattr(api, "request", search)
        hits = backend.operations.search_stores(StoreSearchRequest(query=StoreSearchQuery("API resilience")))
        assert len(hits) == 1
        assert hits[0].store_uri == STORE
        assert hits[0].match == expected
        assert hits[0].browser_url == "https://github.com/Alice/Store"
        assert len(requests) == 1

    @pytest.mark.parametrize(
        ("repository_link", "expected"),
        [
            ({}, None),
            ({"html_url": "https://github.com/Alice/Store"}, "https://github.com/Alice/Store"),
            ({"html_url": "https://github.com/alice/other"}, None),
            ({"html_url": "https://other.example/alice/store"}, None),
            ({"html_url": "https://github.com/alice/store?token=secret"}, None),
            ({"html_url": "http://github.com/alice/store"}, None),
        ],
    )
    def test_candidate_has_the_shape_github_returns(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, repository_link: dict, expected: str | None
    ) -> None:
        """GitHub's code search names the repository ``full_name`` and sends the whole repository object."""
        api, backend = setup_backend
        listing = {
            "total_count": 1,
            "incomplete_results": False,
            "items": [
                {
                    "name": "csp_store.json",
                    "path": ".csp_store/csp_store.json",
                    "sha": "0" * 40,
                    "html_url": "https://github.com/alice/store/blob/main/.csp_store/csp_store.json",
                    "score": 1.0,
                    "repository": {
                        "id": 1,
                        "name": "store",
                        "full_name": "alice/store",
                        "private": True,
                        "owner": {"login": "alice", "type": "User"},
                        **repository_link,
                    },
                }
            ],
        }
        monkeypatch.setattr(api, "request", lambda *_: listing)

        hits = backend.operations.search_stores(StoreSearchRequest())

        assert [hit.store_uri for hit in hits] == [STORE]
        assert hits[0].browser_url == expected

    def test_a_camel_case_repository_name_is_not_what_github_returns(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A repository without ``full_name`` is a host failure, as for any malformed candidate."""
        api, backend = setup_backend
        listing = {
            "total_count": 1,
            "items": [{"path": ".csp_store/csp_store.json", "repository": {"fullName": "alice/store"}}],
        }
        monkeypatch.setattr(api, "request", lambda *_: listing)

        with pytest.raises(OperationError) as error:
            backend.operations.search_stores(StoreSearchRequest())

        assert error.value.code == "Unavailable"

    @pytest.mark.parametrize(
        "fragments",
        [
            None,
            {},
            [None],
            [{"property": "content", "fragment": 42}],
            [{"property": "content", "fragment": "API", "matches": [None]}],
        ],
    )
    def test_invalid_native_evidence_fails_explicitly(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, fragments: object
    ) -> None:
        """Malformed host evidence cannot masquerade as a valid listing."""
        api, backend = setup_backend
        monkeypatch.setattr(
            api,
            "request",
            lambda *_args, **_kwargs: {
                "total_count": 1,
                "items": [
                    {
                        "path": ".csp_store/csp_store.json",
                        "repository": {"full_name": "alice/store"},
                        "text_matches": fragments,
                    }
                ],
            },
        )
        with pytest.raises(OperationError) as error:
            backend.operations.search_stores(StoreSearchRequest(query=StoreSearchQuery("API")))
        assert error.value.code == "Unavailable"

    @pytest.mark.parametrize("text", ["testing", "REVIEWED craft", "github.com/alice", "description"])
    def test_native_metadata_search_needs_only_search_pages(self, setup_backend: BackendSetup, text: str) -> None:
        """Metadata keys and values are searched without per-store reads."""
        api, backend = setup_backend
        seed(api, "alice/other")
        data = json.loads(api.files("alice/other")[".csp_store/csp_store.json"])
        data["description"] = "Unrelated"
        data["guidelines"] = "Other"
        data["curator"] = {"uri": "github.com/bob"}
        api.seed("alice/other", {".csp_store/csp_store.json": json.dumps(data).encode()})
        api.search_stores = ["alice/other", "alice/store"]
        api.calls.clear()
        result = backend.operations.search_stores(StoreSearchRequest(query=StoreSearchQuery(text)))
        expected = (
            (StoreUri("csp+https://github.com/alice/other"), STORE)
            if text in {"description", "github.com/alice"}
            else (STORE,)
        )
        assert tuple(hit.store_uri for hit in result) == expected
        assert len(api.calls) == 1
        assert api.calls[0][0].startswith("search/code?")
        query = parse_qs(urlsplit(api.calls[0][0]).query)["q"][0]
        assert query.endswith("in:file filename:csp_store.json path:.csp_store")

    def test_search_text_cannot_inject_native_qualifiers(self, setup_backend: BackendSetup) -> None:
        """Quoted user words cannot override the configured search scope."""
        api, backend = setup_backend
        api.search_stores = ["alice/store"]
        backend.operations.search_stores(
            StoreSearchRequest(
                store_uri_prefix="csp+https://github.com/alice/",
                query=StoreSearchQuery('repo:evil/store " OR user:bob'),
            )
        )
        query = parse_qs(urlsplit(api.calls[-1][0]).query)["q"][0]
        assert (
            query
            == '"repo:evil/store" "\\"" "OR" "user:bob" in:file filename:csp_store.json path:.csp_store user:alice'
        )

    @pytest.mark.parametrize(
        ("prefix", "expected"),
        [
            ("csp+https://github.com/alice/", "csp+https://github.com/alice/platform-java"),
            ("csp+https://github.com/alice/platform-p", "csp+https://github.com/alice/platform-python"),
            ("csp+https://github.com/alice/missing", None),
            ("csp+https://github.com/ALICE/", None),
        ],
    )
    def test_prefix_filters_before_limit(self, setup_backend: BackendSetup, prefix: str, expected: str | None) -> None:
        """Namespace and partial store-name matches are selected before limiting candidates."""
        api, _ = setup_backend
        api.search_stores = ["alice-other/aaa", "alice/platform-java", "alice/platform-python", "alice/testing"]
        for name in api.search_stores:
            seed(api, name)
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)

        result = backend.operations.search_stores(StoreSearchRequest(limit=1, store_uri_prefix=prefix))

        assert tuple(hit.store_uri for hit in result) == ((StoreUri(expected),) if expected else ())
        endpoint = next(endpoint for endpoint, _, _ in api.calls if endpoint.startswith("search/"))
        assert parse_qs(urlsplit(endpoint).query)["q"] == ["filename:csp_store.json path:.csp_store user:alice"]
        assert not any(endpoint == "repos/alice-other/aaa" for endpoint, _, _ in api.calls)

    @pytest.mark.parametrize(
        ("prefix", "code"),
        [
            ("csp+https://other.example.com/alice/", "InvalidParameter"),
            ("csp+other://alice/", "UnsupportedScheme"),
            ("csp+https://code.example.com/alice:bad/", "InvalidParameter"),
        ],
    )
    def test_prefix_cannot_change_registration(self, setup_backend: BackendSetup, prefix: str, code: str) -> None:
        """Reject other schemes, other hosts and invalid owners before host requests."""
        api, _ = setup_backend
        backend = BackendFactory().github(
            hosts=("code.example.com",), apis={"code.example.com": api}, cache_enabled=False
        )
        with pytest.raises(OperationError) as error:
            backend.operations.search_stores(StoreSearchRequest(store_uri_prefix=prefix))
        assert error.value.code == code
        assert api.calls == []

    @pytest.mark.parametrize(
        "prefix", ["csp+https://", "csp+https://code.example.com/", "csp+https://code.example.com/alice/st"]
    )
    def test_enterprise_prefix(self, setup_backend: BackendSetup, prefix: str) -> None:
        """Scheme, host and partial repository prefixes stay within the registered host."""
        api, _ = setup_backend
        api.search_stores = ["alice/store"]
        backend = BackendFactory().github(
            hosts=("code.example.com",), apis={"code.example.com": api}, cache_enabled=False
        )
        assert tuple(
            hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest(store_uri_prefix=prefix))
        ) == (StoreUri("csp+https://code.example.com/alice/store"),)

    def test_namespace_query_does_not_use_global_index(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A namespace can be searched even when the host-wide index exceeds its bound."""
        api, _ = setup_backend
        request = api.request

        def scoped_request(endpoint: str) -> dict:
            if endpoint.startswith("search/"):
                query = parse_qs(urlsplit(endpoint).query)["q"][0]
                if query == "filename:csp_store.json path:.csp_store user:alice":
                    return {
                        "items": [{"path": ".csp_store/csp_store.json", "repository": {"full_name": "alice/store"}}],
                        "total_count": 1,
                    }
                return {"items": [], "total_count": 1001}
            return request(endpoint)

        monkeypatch.setattr(api, "request", scoped_request)
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
        assert tuple(
            hit.store_uri
            for hit in backend.operations.search_stores(
                StoreSearchRequest(store_uri_prefix="csp+https://github.com/alice/")
            )
        ) == (STORE,)

    def test_stable_bounded_candidates_and_access_changes(self, setup_backend: BackendSetup) -> None:
        """Return unique canonical locations and recheck access on every request."""
        api, _ = setup_backend
        seed(api, "alice/other")
        api.search_stores = ["alice/store", "alice/other", "ALICE/OTHER"]
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)

        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest(1))) == (
            StoreUri("csp+https://github.com/alice/other"),
        )
        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == (
            StoreUri("csp+https://github.com/alice/other"),
            STORE,
        )
        api.repos["alice/other"]["read"] = False
        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest(1))) == (STORE,)
        assert all(method == "GET" for _, method, _ in api.calls)
        assert not any("/git/" in endpoint for endpoint, _, _ in api.calls)

    def test_default_limit_and_enterprise_scope(self, setup_backend: BackendSetup) -> None:
        """Enforce the default bound and derive locations from the registered host."""
        api, _ = setup_backend
        api.search_stores = [f"alice/store-{index:03}" for index in range(101)]
        for name in api.search_stores:
            seed(api, name)
        backend = BackendFactory().github(
            hosts=("code.example.com",), apis={"code.example.com": api}, cache_enabled=False
        )

        stores = backend.operations.search_stores(StoreSearchRequest())

        assert len(stores) == StoreSearchRequest().limit
        assert str(stores[0].store_uri) == "csp+https://code.example.com/alice/store-000"

    @pytest.mark.parametrize("failure", [{"incomplete_results": True}, {"total_count": 1001}])
    def test_incomplete_store_search_fails(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, failure: dict
    ) -> None:
        """A failed host listing cannot look like a successful empty result."""
        api, _ = setup_backend
        request = api.request
        monkeypatch.setattr(
            api, "request", lambda endpoint: failure if endpoint.startswith("search/") else request(endpoint)
        )
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
        with pytest.raises(OperationError) as error:
            backend.operations.search_stores(StoreSearchRequest())
        assert error.value.code == "Unavailable"

    @pytest.mark.parametrize("name", ["alice/bad name", "alice", "alice/store/extra"])
    def test_invalid_candidate_fails_store_search(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """A malformed repository name from the host index is a host failure, not a crash."""
        api, _ = setup_backend
        request = api.request
        listing = {
            "items": [{"path": ".csp_store/csp_store.json", "repository": {"full_name": name}}],
            "total_count": 1,
        }
        monkeypatch.setattr(
            api, "request", lambda endpoint: listing if endpoint.startswith("search/") else request(endpoint)
        )
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
        with pytest.raises(OperationError) as error:
            backend.operations.search_stores(StoreSearchRequest())
        assert error.value.code == "Unavailable"

    def test_authentication_change_fails(self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
        """Do not return candidates collected under a previous caller's identity."""
        api, _ = setup_backend
        api.search_stores = ["alice/store"]
        request = api.request

        def change_actor(endpoint: str) -> dict:
            result = request(endpoint)
            if endpoint.startswith("search/"):
                api.actor = "bob"
            return result

        monkeypatch.setattr(api, "request", change_actor)
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
        with pytest.raises(OperationError) as error:
            backend.operations.search_stores(StoreSearchRequest())
        assert error.value.code == "Unauthenticated"
        assert error.value.details.reason == "authentication_changed"

    @pytest.mark.parametrize("count", [0, 10, 101, 1000])
    def test_store_search_only_reads_search_pages(self, setup_backend: BackendSetup, count: int) -> None:
        """Candidate listing needs one authorized search request per page."""
        api, backend = setup_backend
        api.search_stores = [f"alice/store-{number:04}" for number in reversed(range(count))]
        for location in api.search_stores:
            seed(api, location)
        api.calls.clear()

        stores = backend.operations.search_stores(StoreSearchRequest(limit=1))

        assert tuple(hit.store_uri for hit in stores) == (
            (StoreUri("csp+https://github.com/alice/store-0000"),) if count else ()
        )
        assert len(api.calls) == max(1, (count + 99) // 100)
        assert all(endpoint.startswith("search/code?") and method == "GET" for endpoint, method, _ in api.calls)

    def test_metadata_candidate_requires_store_resolution(self, setup_backend: BackendSetup) -> None:
        """A matching path does not establish valid store documents."""
        api, backend = setup_backend
        api.seed("alice/invalid", {".csp_store/csp_store.json": b"{}"})
        api.search_stores = ["alice/invalid"]
        candidate = StoreUri("csp+https://github.com/alice/invalid")

        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == (candidate,)
        reply = dispatch_line(
            Dispatcher(backend),
            dump({"jsonrpc": "2.0", "id": 1, "method": "stores/resolve", "params": {"store_uri": str(candidate)}}),
        )

        assert reply["error"]["code"] == INVALID_STORED_DATA

    def test_direct_resolution_does_not_require_search_indexing(self, setup_backend: BackendSetup) -> None:
        """A valid store can be resolved without advertising it in store search."""
        api, backend = setup_backend
        api.search_stores = []

        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == ()
        assert backend.operations.resolve(STORE).store_metadata == api.files("alice/store")[".csp_store/csp_store.json"]

    def test_resolution_rechecks_access_after_store_search(self, setup_backend: BackendSetup) -> None:
        """A returned candidate cannot authorize a later store read."""
        api, backend = setup_backend
        api.search_stores = ["alice/store"]
        assert tuple(hit.store_uri for hit in backend.operations.search_stores(StoreSearchRequest())) == (STORE,)
        api.repos["alice/store"]["read"] = False

        with pytest.raises(OperationError) as error:
            backend.operations.resolve(STORE)

        assert error.value.code == "NotFound"


class TestSearchAcceptance:
    """Search produces current catalog entries with bounded evidence."""

    @pytest.mark.parametrize("target", ["all", "metadata"])
    def test_search_matches_current_name_after_rename(self, setup_backend: BackendSetup, target: str) -> None:
        """Search uses the selected revision name after a rename."""
        _, backend = setup_backend
        files = revision_files("previous-name")
        first = backend.operations.publish(URI, files)
        backend.operations.update(URI, revision_files("current-name", prior=files), first.index.digest)

        request = SearchRequest(stores=(STORE,), target=target, query=SearchQuery("PREVIOUS-NAME"))
        assert backend.operations.search(request).hits == ()
        current = backend.operations.search(replace(request, query=SearchQuery("current-name")))
        assert current.hits[0].craft.uri == URI
        assert current.hits[0].craft.name == "current-name"

    def test_limit_and_current_state(self, setup_backend: BackendSetup) -> None:
        """A bounded search reads current state and prefers active Crafts."""
        _, target = setup_backend
        first = target.operations.publish(URI, revision_files())
        other = CraftUri(STORE, OTHER_ID)
        target.operations.publish(other, revision_files("other", OTHER_ID))
        request = SearchRequest(stores=(STORE,), limit=1)
        page = target.operations.search(request)
        assert len(page.hits) == 1
        assert page.skipped == (ResultLimit(),)
        assert not page.errors
        target.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
        current = target.operations.search(request)
        assert current.hits[0].craft.uri == other
        assert ResultLimit() in current.skipped
        full = target.operations.search(replace(request, limit=2))
        assert {hit.craft.uri for hit in full.hits} == {URI, other}
        assert full.skipped == ()

    def test_search_does_not_fetch_payloads(self, setup_backend: BackendSetup) -> None:
        """Build summaries from verified metadata without reading payload blobs."""
        api, target = setup_backend
        first = target.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
        payload = store_tree(api)[f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/references/support.md"]["sha"]
        api.calls.clear()

        page = target.operations.search(
            SearchRequest(
                stores=(STORE,),
                query=SearchQuery("BOUND"),
                target="metadata",
                author=ACTOR,
                kind="procedure",
            )
        )

        assert [hit.craft.uri for hit in page.hits] == [URI]
        assert not any(endpoint.endswith("/git/blobs/" + payload) for endpoint, _, _ in api.calls)

    @pytest.mark.parametrize(
        ("query", "kind"), [("retry missing", "procedure"), ("retry", "intention"), ("unmatched", "procedure")]
    )
    def test_search_requires_text_and_filter_matches(self, setup_backend: BackendSetup, query: str, kind: str) -> None:
        """Apply the toolbox predicate before including a verified summary in results."""
        _, target = setup_backend
        target.operations.publish(URI, revision_files())

        page = target.operations.search(
            SearchRequest(stores=(STORE,), query=SearchQuery(query, match="phrase"), kind=kind)
        )

        assert page.hits == ()

    def test_default_scope_uses_store_search(self, setup_backend: BackendSetup) -> None:
        """Return published Crafts from stores returned by the host search."""
        api, backend = setup_backend
        api.search_stores = ["alice/store"]
        backend.operations.publish(URI, revision_files())

        page = backend.operations.search(SearchRequest())

        assert [hit.craft.uri for hit in page.hits] == [URI]

    def test_revoked_current_is_hidden(self, setup_backend: BackendSetup) -> None:
        """Search excludes a revoked default revision."""
        _, target = setup_backend
        first = target.operations.publish(URI, revision_files())
        target.operations.revoke(CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), first.index.digest)
        assert target.operations.search(SearchRequest(stores=(STORE,))).hits == ()

    def test_clear_revocation(self, setup_backend: BackendSetup) -> None:
        """Restore a revision to search results after explicitly clearing revocation."""
        _, target = setup_backend
        first = target.operations.publish(URI, revision_files())
        pinned = CraftUri(STORE, ID, first.revision)
        revoked = target.operations.revoke(pinned, LifecycleChange("Unsafe"), first.index.digest)

        result = target.operations.revoke(pinned, LifecycleClear("Review complete"), revoked.index.digest)

        assert result.index.revisions[first.revision].revoked is None
        assert (
            target.operations.search(SearchRequest(stores=(STORE,))).hits[0].craft.default_revision_digest
            == first.revision
        )


class TestSearchRejection:
    """Unavailable and corrupt stores fail explicitly on every request."""

    def test_search_invalid_store_is_not_silently_omitted(self, setup_backend: BackendSetup) -> None:
        """Identify a corrupt store instead of silently omitting it."""
        api, backend = setup_backend
        backend.operations.publish(URI, revision_files())
        tree = api.commits[api.repos["alice/store"]["head"]]["tree"]["sha"]
        index_path = f".csp_store/crafts/{OTHER_ID}/craft_index.json"
        api.trees[tree][index_path] = {
            "path": index_path,
            "type": "blob",
            "mode": "100644",
            "sha": api.blob(b"{}"),
            "size": 2,
        }
        result = backend.operations.search(SearchRequest(stores=(STORE,)))
        assert result.skipped or result.errors
        assert result.errors[0].code == "InvalidStoredData"

    def test_repeated_search_rechecks_access(self, setup_backend: BackendSetup) -> None:
        """A previous result does not preserve access to a store."""
        api, backend = setup_backend
        backend.operations.publish(URI, revision_files())
        request = SearchRequest(stores=(STORE,))
        assert backend.operations.search(request).hits
        api.repos["alice/store"]["read"] = False
        result = backend.operations.search(request)
        assert result.hits == ()
        assert result.errors[0].code == "NotFound"

    @pytest.mark.parametrize(
        ("filename", "before", "after"),
        [
            pytest.param("craft_manifest.json", b'"csp_spec":"0.19.0"', b'"csp_spec":"0.19.1"', id="manifest-digest"),
            pytest.param("CRAFT.md", b"Bound retries", b"Other retries", id="metadata-hash"),
        ],
    )
    def test_search_rejects_integrity_failure(
        self, setup_backend: BackendSetup, filename: str, before: bytes, after: bytes
    ) -> None:
        """Retain healthy results when another store fails integrity checks."""
        api, target = setup_backend
        first = target.operations.publish(URI, revision_files())
        seed(api, "alice/healthy")
        healthy = StoreUri("csp+https://github.com/alice/healthy")
        target.operations.publish(CraftUri(healthy, ID), revision_files())
        tree = store_tree(api)
        path = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/{filename}"
        raw = api.blobs[tree[path]["sha"]]
        corrupted = raw.replace(before, after)
        assert corrupted != raw
        assert len(corrupted) == len(raw)
        tree[path].update(sha=api.blob(corrupted), size=len(corrupted))

        result = target.operations.search(
            SearchRequest(stores=(STORE, healthy), query=SearchQuery("Bound"), target="content")
        )
        assert [hit.craft.uri.store for hit in result.hits] == [healthy]
        assert result.skipped or result.errors
        assert result.errors[0].store == STORE
        assert result.errors[0].code == "InvalidStoredData"
