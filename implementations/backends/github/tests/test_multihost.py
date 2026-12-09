"""One GitHub backend serves several hosts through both supported address forms."""

import json
import os
import sys
from pathlib import Path

import pytest
from csp_sdk.backend import Backend, LifecycleChange, ResultLimit, SearchRequest, StoreSearchRequest
from csp_sdk.client import Client, MemoryIndexState, connect_stdio
from csp_sdk.client.connections import Connection, Connections
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import digest
from helpers import ID, STORE, URI, revision_files, seed

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub

HOST = "code.example"
ENTERPRISE = StoreUri(f"csp+https://{HOST}/alice/store")
ENTERPRISE_URI = CraftUri(ENTERPRISE, ID)
EXPLICIT = StoreUri("csp+https://github.com/Alice/Store")


def host_api(host: str) -> FakeGitHub:
    """Compose a host with independent storage and authentication state."""
    api = FakeGitHub()
    seed(api)
    if host != "github.com":
        files = api.files("alice/store")
        metadata = json.loads(files[".csp_store/csp_store.json"])
        metadata["uri"] = str(ENTERPRISE)
        files[".csp_store/csp_store.json"] = json.dumps(metadata).encode()
        api.seed("alice/store", files)
    api.search_stores = ["alice/store"]
    return api


def multihost() -> tuple[FakeGitHub, FakeGitHub, Backend]:
    """Provide the production router over independently composed host services."""
    public_api, enterprise_api = host_api("github.com"), host_api(HOST)
    binding = BackendFactory().github(
        hosts=("github.com", HOST), apis={"github.com": public_api, HOST: enterprise_api}, cache_enabled=False
    )
    return public_api, enterprise_api, binding


def test_one_client_keeps_hosts_separate_and_shortcuts_together() -> None:
    """Aliases share revocation while identical craft IDs on other hosts stay independent."""
    _, _, binding = multihost()
    client = Client(binding, MemoryIndexState())
    published = client.publisher.publish(URI, revision_files())
    enterprise = client.publisher.publish(ENTERPRISE_URI, revision_files())
    held = client.fetch(CraftUri(EXPLICIT, ID))
    held_enterprise = client.fetch(ENTERPRISE_URI)
    client.revoker.revoke(CraftUri(STORE, ID, published.revision), LifecycleChange("Unsafe"), published.index.digest)
    with pytest.raises(OperationError, match="revoked"):
        held.for_use()
    assert held_enterprise.for_use().digest == enterprise.revision


def test_mixed_host_search_has_one_global_limit_and_deduplicates_aliases() -> None:
    """Search visits every selected host and emits one truncation marker."""
    public, enterprise, binding = multihost()
    operations = binding.operations
    operations.publish(URI, revision_files())
    operations.publish(ENTERPRISE_URI, revision_files())
    public.calls.clear()
    enterprise.calls.clear()
    result = operations.search(SearchRequest(stores=(STORE, EXPLICIT, ENTERPRISE), limit=1))
    assert len(result.hits) == 1
    assert sum(isinstance(item, ResultLimit) for item in result.skipped) == 1
    assert not result.errors
    endpoint = "repos/alice/store/git/ref/heads/main"
    snapshot = {"owner": "alice", "name": "store"}
    for api in (public, enterprise):
        assert (
            sum(
                path == endpoint or (path == "graphql" and body["variables"] == snapshot) for path, _, body in api.calls
            )
            == 1
        )


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        (None, (ENTERPRISE, STORE)),
        ("CSP+HTTPS://github.com/alice/", (STORE,)),
        ("csp+https://github.com/alice/", (STORE,)),
        ("csp+https://github.com/alice/", (StoreUri("csp+https://github.com/alice/store"),)),
        (f"CSP+HTTPS://{HOST}/alice/", (ENTERPRISE,)),
        (f"csp+https://{HOST}/alice/", (ENTERPRISE,)),
        ("csp+https://code.", (ENTERPRISE,)),
    ],
)
def test_store_search_preserves_requested_address_form(prefix: str | None, expected: tuple[StoreUri, ...]) -> None:
    """Literal prefix filtering runs on returned addresses rather than comparison keys."""
    _, _, binding = multihost()
    assert (
        tuple(hit.store_uri for hit in binding.operations.search_stores(StoreSearchRequest(store_uri_prefix=prefix)))
        == expected
    )
    assert len(binding.operations.search_stores(StoreSearchRequest(limit=1))) == 1


def test_scope_rejection_precedes_access_on_every_host() -> None:
    """All explicit search addresses are checked before accessing an earlier valid store."""
    public, enterprise, binding = multihost()
    public.calls.clear()
    enterprise.calls.clear()
    outside = StoreUri("csp+https://unconfigured.example/alice/store")
    with pytest.raises(OperationError) as error:
        binding.operations.search(SearchRequest(stores=(STORE, outside)))
    assert error.value.reason == "backend_scope_mismatch"
    with pytest.raises(OperationError):
        binding.operations.fetch(CraftUri(outside, ID))
    assert public.calls == enterprise.calls == []


@pytest.mark.parametrize(
    "address",
    ["csp+https://github.com/alice/", "csp+https://github.com/alice//store", f"csp+https://{HOST}/alice//store"],
)
def test_malformed_locations_fail_before_reads_or_writes(address: str) -> None:
    """Generic URI syntax cannot bypass GitHub repository validation or reach an API."""
    public, enterprise, binding = multihost()
    public.calls.clear()
    enterprise.calls.clear()
    with pytest.raises(CspError):
        binding.operations.fetch(CraftUri(StoreUri(address), ID))
    assert public.calls == enterprise.calls == []


def test_unavailable_store_on_one_host_retains_other_host_results() -> None:
    """Per-store failures preserve the independent successful host's search results."""
    _, enterprise, binding = multihost()
    binding.operations.publish(URI, revision_files())
    enterprise.repos["alice/store"]["read"] = False
    result = binding.operations.search(SearchRequest(stores=(STORE, ENTERPRISE)))
    assert tuple(hit.craft.uri for hit in result.hits) == (URI,)
    assert tuple(failure.store for failure in result.errors) == (ENTERPRISE,)


def test_shortcut_cannot_bypass_same_store_source_rejection() -> None:
    """Raw operations reject cross-form source aliases before store access."""
    public, enterprise, binding = multihost()
    published = binding.operations.publish(URI, revision_files())
    public.calls.clear()
    enterprise.calls.clear()
    with pytest.raises(OperationError, match="another store"):
        binding.operations.publish(CraftUri(EXPLICIT, ID), revision_files(), CraftUri(STORE, ID, published.revision))
    assert public.calls == []
    assert enterprise.calls == []


def test_factory_defaults_cache_host_sets_and_keep_authentication_independent() -> None:
    """Factory defaults and cached host sets do not merge authenticated identities."""
    public, enterprise = host_api("github.com"), host_api(HOST)
    enterprise.actor = "bob"
    factory = BackendFactory()
    default = factory.github(apis={"github.com": public}, cache_enabled=False)
    assert default.addressing.schemes == frozenset({"csp+https"})
    binding = factory.github(
        hosts=("github.com", HOST), apis={"github.com": public, HOST: enterprise}, cache_enabled=False
    )
    assert factory.github(hosts=(HOST.upper(), "GITHUB.COM"), cache_enabled=False) is binding
    binding.operations.publish(URI, revision_files())
    result = binding.operations.publish(ENTERPRISE_URI, revision_files())
    assert result.index.revisions[result.revision].by == f"{HOST}/bob"
    assert {hit.craft.uri.store for hit in binding.operations.search(SearchRequest()).hits} == {STORE, ENTERPRISE}


def test_factory_rejects_unconfigured_or_duplicate_api_dependencies() -> None:
    """Explicit transport injection cannot silently replace another host's credentials."""
    with pytest.raises(ValueError, match="configured hosts"):
        BackendFactory().github(apis={HOST: FakeGitHub()}, cache_enabled=False)
    with pytest.raises(ValueError, match="duplicate host aliases"):
        BackendFactory().github(apis={"github.com": FakeGitHub(), "GITHUB.COM": FakeGitHub()}, cache_enabled=False)


def test_cross_host_publication_checks_accessible_source_history() -> None:
    """A source on another configured host is verified before destination mutation."""
    public, enterprise, binding = multihost()
    published = binding.operations.publish(URI, revision_files())
    public.calls.clear()
    enterprise.calls.clear()
    with pytest.raises(OperationError) as error:
        binding.operations.publish(
            ENTERPRISE_URI, revision_files("forged-copy"), CraftUri(STORE, ID, published.revision)
        )
    assert error.value.code == "InvalidSubmission"
    assert "provenance" in str(error.value.__cause__)
    assert public.calls
    assert enterprise.calls == []


@pytest.mark.parametrize("source_store", ["csp+demo://upstream/store", "csp+https://github.com/alice/upstream"])
@pytest.mark.parametrize("operation", ["publish", "update"])
def test_publication_preserves_sources_without_a_registration(source_store: str, operation: str) -> None:
    """Unregistered sources stay unverified claims through publication, update, and later use."""
    backend = BackendFactory().github(hosts=(HOST,), apis={HOST: host_api(HOST)}, cache_enabled=False)
    files = revision_files()
    source = CraftUri(StoreUri(source_store), ID, digest(files.get("craft_manifest.json").content))
    if operation == "publish":
        result = backend.operations.publish(ENTERPRISE_URI, files, source)
    else:
        first = backend.operations.publish(ENTERPRISE_URI, files)
        result = backend.operations.update(
            ENTERPRISE_URI, revision_files("derived-helper", prior=files), first.index.digest, source
        )

    assert result.index.revisions[result.revision].source == source
    fetched = Client(backend, MemoryIndexState()).fetch(ENTERPRISE_URI)
    assert fetched.upstream == "unknown"
    with pytest.warns(UserWarning, match="upstream state could not be verified"):
        assert fetched.for_use().digest == result.revision


def test_multihost_stdio_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    """One real subprocess supports both address forms and independent hosts."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent), prepend=os.pathsep)
    hosts = ("github.com", HOST)
    source = (
        "from test_multihost import host_api, HOST; from csp_backend_github.factory import BackendFactory; "
        "from csp_sdk.server import serve_stdio; "
        "backend = BackendFactory().github(hosts=('github.com', HOST), "
        "apis={'github.com': host_api('github.com'), HOST: host_api(HOST)}, cache_enabled=False); serve_stdio(backend)"
    )
    registration = BackendFactory.github_stdio(hosts=hosts, command=(sys.executable, "-c", source))
    with connect_stdio({"github": registration}, MemoryIndexState()) as client:
        published = client.publisher.publish(URI, revision_files())
        client.publisher.publish(ENTERPRISE_URI, revision_files())
        held = client.fetch(CraftUri(EXPLICIT, ID))
        assert {
            hit.craft.uri.store for hit in client.search.search(SearchRequest(stores=(EXPLICIT, ENTERPRISE))).hits
        } == {STORE, ENTERPRISE}
        assert tuple(hit.store_uri for hit in client.store_search.search(store_uri_prefix=f"csp+https://{HOST}/")) == (
            ENTERPRISE,
        )
        client.revoker.revoke(
            CraftUri(STORE, ID, published.revision), LifecycleChange("Unsafe"), published.index.digest
        )
        with pytest.raises(OperationError, match="revoked"):
            held.for_use()
        assert client.fetch(ENTERPRISE_URI).for_use().metadata.id == ID


def test_stdio_defaults_generate_matching_host_configuration() -> None:
    """The helper supplies address rules and matching process arguments together."""
    registration = BackendFactory.github_stdio(hosts=("github.com", HOST))
    assert registration.command == (
        "csp-backend-github",
        "serve",
        "--stdio",
        "--host",
        HOST,
        "--host",
        "github.com",
    )
    registration.addressing.validate_store(EXPLICIT)
    registration.addressing.validate_store(ENTERPRISE)


def test_separately_built_hosts_compose_in_application_connections() -> None:
    """Two factory backends share GitHub identity, so an application can route between them."""
    public = BackendFactory().github(hosts=("github.com",), apis={"github.com": FakeGitHub()}, cache_enabled=False)
    enterprise = BackendFactory().github(hosts=(HOST,), apis={HOST: FakeGitHub()}, cache_enabled=False)
    connections = Connections({"public": Connection(backend=public), "work": Connection(backend=enterprise)})
    assert connections.addressing.scope == public.addressing.scope | enterprise.addressing.scope
    connections.validate_store(StoreUri("csp+https://GitHub.com/Alice/Store"))
    connections.validate_store(StoreUri(f"csp+https://{HOST.upper()}/alice/store"))
    with pytest.raises(OperationError) as error:
        connections.validate_store(StoreUri("csp+https://other.example/alice/store"))
    assert error.value.reason == "backend_scope_mismatch"
