"""GitHub equality across storage, consumer state and registered RPC boundaries."""

import json

import pytest
from csp_sdk.backend import LifecycleChange, SearchRequest
from csp_sdk.client import Client, MemoryIndexState, connect_stdio
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri, StoreUri
from helpers import ID, STORE, URI, BackendSetup, capability, revision_files, seed, store_tree
from test_stdio import registration

from csp_backend_github.addressing import GitHubAddressing, store_identity
from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import Repository
from csp_backend_github.testing.fake_github import FakeGitHub

ALIAS = StoreUri("csp+https://github.com/Alice/Store")
ALIAS_URI = CraftUri(ALIAS, ID)


def test_factory_caches_operations_with_their_identity_policy() -> None:
    """One host registration owns both operations and comparison semantics."""
    factory = BackendFactory()
    binding = factory.github(hosts=("GitHub.com",), apis={"GitHub.com": FakeGitHub()}, cache_enabled=False)
    assert factory.github(hosts=("github.com",), cache_enabled=False) is binding
    assert binding.addressing.schemes == frozenset({"csp+https"})
    assert binding.addressing.store_identity(ALIAS) == STORE


@pytest.mark.parametrize("hosts", [("github.com",), ("code.example",), ("github.com", "code.example")])
def test_stdio_registration_supplies_literal_github_scopes(hosts: tuple[str, ...]) -> None:
    """Trusted process configuration includes hosts and preserves repository spelling."""
    command = ("csp-backend-github", "serve", "--stdio")
    registration = BackendFactory.github_stdio(hosts=hosts, command=command)
    assert registration.addressing.scope == frozenset(f"csp+https://{host}/" for host in hosts)
    assert registration.command == command
    assert registration.addressing.store_identity(ALIAS) == ALIAS


def test_stdio_registration_requires_configured_hosts() -> None:
    """A registration cannot advertise GitHub addressing without a configured host."""
    with pytest.raises(ValueError, match="nonempty"):
        BackendFactory.github_stdio(hosts=(), command=("backend",))


@pytest.mark.parametrize(
    ("address", "key"),
    [
        ("csp+https://github.com/Alice/Store", "csp+https://github.com/alice/store"),
        ("csp+https://HOST.example/Alice/Store", "csp+https://host.example/alice/store"),
        ("csp+custom://Alice/Store", "csp+custom://Alice/Store"),
        ("csp+file://workspace/Store", "csp+file://workspace/Store"),
    ],
)
def test_identity_is_idempotent_and_preserves_unknown_schemes(address: str, key: str) -> None:
    """Known GitHub locations compare without changing opaque schemes or source addresses."""
    store = StoreUri(address)
    assert store_identity(store) == StoreUri(key)
    assert store_identity(store_identity(store)) == store_identity(store)
    assert str(store) == address.replace("HOST.example", "host.example")


def test_distinct_hosts_schemes_and_repositories_stay_distinct() -> None:
    """Identity equality cannot combine independently configured authorities."""
    stores = [
        "csp+https://github.com/alice/store",
        "csp+https://github.com/other/store",
        "csp+https://github.com/alice/other",
        "csp+https://different.example/alice/store",
        "csp+https://one.example/alice/store",
        "csp+https://two.example/alice/store",
    ]
    assert len({store_identity(StoreUri(store)) for store in stores}) == len(stores)


@pytest.mark.parametrize("verified", [False, True])
def test_aliases_support_all_craft_operations(setup_backend: BackendSetup, *, verified: bool) -> None:
    """Publication, retrieval, update, search and lifecycle use one store identity."""
    _, backend = setup_backend
    state = MemoryIndexState()
    target = Client(backend, state) if verified else backend.operations
    files = revision_files()
    published = capability(target, "publish").publish(ALIAS_URI, files)
    held = target.fetch(ALIAS_URI)
    updated = capability(target, "update").update(URI, revision_files("second", prior=files), published.index.digest)
    page = capability(target, "search").search(SearchRequest(stores=(ALIAS, STORE)))
    assert tuple(hit.craft.uri for hit in page.hits) == (URI,)
    deprecated = capability(target, "deprecate").deprecate(ALIAS_URI, LifecycleChange("Retired"), updated.index.digest)
    revoked = capability(target, "revoke").revoke(
        CraftUri(STORE, ID, published.revision), LifecycleChange("Unsafe"), deprecated.index.digest
    )
    assert revoked.index.revisions[published.revision].revoked is not None
    if verified:
        with pytest.raises(OperationError, match="revoked"):
            held.for_use()
    assert backend.operations.resolve(ALIAS).store_metadata == backend.operations.resolve(STORE).store_metadata


def test_same_store_source_alias_fails_before_store_access(setup_backend: BackendSetup) -> None:
    """A source cannot bypass same-store rejection through owner or repository case."""
    api, backend = setup_backend
    files = revision_files()
    published = backend.operations.publish(URI, files)
    api.calls.clear()
    with pytest.raises(OperationError, match="another store") as error:
        backend.operations.publish(ALIAS_URI, files, CraftUri(STORE, ID, published.revision))
    assert not error.value.retryable
    assert api.calls == []


def test_cross_store_source_preserves_spelling(setup_backend: BackendSetup) -> None:
    """Comparison keys never rewrite publication history."""
    api, backend = setup_backend
    files = revision_files()
    original = backend.operations.publish(URI, files)
    seed(api, "alice/other")
    destination = CraftUri(StoreUri("csp+https://github.com/Alice/Other"), ID)
    source = CraftUri(ALIAS, ID, original.revision)
    result = backend.operations.publish(destination, files, source)
    assert result.index.revisions[original.revision].source == source
    assert result.index.document()["revisions"][original.revision]["source"] == str(source)
    assert backend.operations.fetch(destination).index.raw == result.index.raw


def test_stored_source_alias_is_rejected(setup_backend: BackendSetup) -> None:
    """The shared file reader rejects a same-store alias in authoritative history."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files())
    document = published.index.document()
    document["revisions"][published.revision]["source"] = f"{ALIAS_URI}@{published.revision}"
    raw = json.dumps(document).encode()
    entry = store_tree(api)[f".csp_store/crafts/{ID}/craft_index.json"]
    entry.update(sha=api.blob(raw), size=len(raw))
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(URI)
    assert "another store" in str(error.value.__cause__)
    assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "craft_index"}}


def test_enterprise_host_alias_keeps_exact_metadata_and_host_scope() -> None:
    """Host case equality permits aliases without authorizing a different host."""
    api = FakeGitHub()
    seed(api)
    alias = StoreUri("csp+https://ENTERPRISE.example.com/Alice/Store")
    canonical = StoreUri("csp+https://enterprise.example.com/alice/store")
    entry = store_tree(api)[".csp_store/csp_store.json"]
    metadata = json.loads(api.blobs[entry["sha"]])
    metadata["uri"] = str(canonical)
    raw = json.dumps(metadata).encode()
    entry.update(sha=api.blob(raw), size=len(raw))
    factory = BackendFactory()
    backend = factory.github(
        hosts=("ENTERPRISE.example.com",), apis={"ENTERPRISE.example.com": api}, cache_enabled=False
    )
    assert factory.github(hosts=("enterprise.example.com",), cache_enabled=False) is backend
    assert backend.operations.resolve(alias).store_metadata == raw
    assert backend.operations.resolve(canonical).store_metadata == raw
    repository = Repository(api, GitHubAddressing("enterprise.example.com"))
    api.calls.clear()
    with pytest.raises(OperationError) as error:
        repository.snapshot(StoreUri("csp+https://other.example.com/alice/store"))
    assert error.value.reason == "backend_scope_mismatch"
    assert api.calls == []


def test_repository_rejects_a_multihost_policy() -> None:
    """A host-bound API cannot authorize addresses belonging to a second host."""
    api = FakeGitHub()
    with pytest.raises(ValueError, match="exactly one configured GitHub host"):
        Repository(api, GitHubAddressing("github.com", "enterprise.example"))
    assert api.calls == []


def test_fetch_scope_shares_alias_snapshot(setup_backend: BackendSetup) -> None:
    """One fetch scope validates aliases through the same immutable store snapshot."""
    api, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    api.calls.clear()
    with backend.operations.fetch_scope():
        backend.operations.fetch(URI)
        backend.operations.fetch(ALIAS_URI)
    endpoint = "repos/alice/store/git/ref/heads/main"
    snapshot = {"owner": "alice", "name": "store"}
    assert (
        sum(
            path == endpoint
            or (
                path == "graphql"
                and body["variables"].get("owner") == snapshot["owner"]
                and "commit" not in body["variables"]
            )
            for path, _, body in api.calls
        )
        == 1
    )


def test_alias_revocation_round_trip_over_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    """A real GitHub backend subprocess invalidates an already held alias revision."""
    state = MemoryIndexState()
    with connect_stdio({"github": registration(monkeypatch)}, state) as client:
        published = client.publisher.publish(ALIAS_URI, revision_files())
        held = client.fetch(ALIAS_URI)
        assert held.uri == URI
        client.revoker.revoke(
            CraftUri(STORE, ID, published.revision), LifecycleChange("Unsafe"), published.index.digest
        )
        with pytest.raises(OperationError, match="revoked"):
            held.for_use()
        assert state.get(STORE, ID) is not None
        assert state.get(ALIAS, ID) is None
