"""Backend operation containers accept callables and keep capabilities immutable."""

from dataclasses import FrozenInstanceError, replace

import pytest
from fixtures.read_only_backend import URI, make_backend
from helpers import OTHER_ID, BackendStub

from csp_sdk.backend import (
    Backend,
    BackendOperations,
    FetchResult,
    StdioRegistration,
    UriPrefixAddressing,
)
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model import CraftUri
from csp_sdk.model.identity import StoreUri, exact_store
from csp_sdk.rpc.dispatch import Dispatcher
from csp_sdk.testing import check_rpc_reads


def test_structural_backend_needs_no_sdk_inheritance() -> None:
    """A factory result works across the client, server and contract boundary."""
    backend: Backend = make_backend()
    check_rpc_reads(backend, URI, CraftUri(URI.store, OTHER_ID))
    assert Client(backend, MemoryIndexState()).fetch(URI).for_use().metadata.id == URI.id
    assert Backend not in type(backend).__mro__


def test_rpc_contract_uses_backend_address_policy() -> None:
    """Alias reads use the same local policy for direct and RPC verification."""
    original = make_backend().operations
    alias = StoreUri("csp+demo+https://example/store")

    def fetch(uri: CraftUri) -> FetchResult:
        return replace(original.fetch(replace(uri, store=URI.store)), uri=uri)

    backend = BackendStub(
        BackendOperations(
            fetch=fetch,
            resolve=lambda _: original.resolve(URI.store),
            list_crafts=lambda request: original.list_crafts(replace(request, store=URI.store)),
            search=lambda request: original.search(replace(request, stores=None)),
            content_search=False,
        ),
        addressing=UriPrefixAddressing(
            "csp+demo://", "csp+demo+https://", store_identity=lambda store: URI.store if store == alias else store
        ),
    )
    check_rpc_reads(backend, CraftUri(alias, URI.id), CraftUri(alias, OTHER_ID))


def test_plain_functions_pass_read_contract_and_verified_client() -> None:
    """Functions need no inheritance, decorator, or schema to supply a backend."""
    operations = make_backend().operations

    def fetch(uri: CraftUri) -> FetchResult:
        return operations.fetch(uri)

    backend = BackendStub(
        operations=BackendOperations(
            fetch=fetch,
            resolve=operations.resolve,
            list_crafts=operations.list_crafts,
            search=operations.search,
            content_search=False,
        ),
        addressing=UriPrefixAddressing("csp+demo://"),
    )
    uri = URI
    check_rpc_reads(backend, uri, CraftUri(uri.store, OTHER_ID))
    assert Client(backend, MemoryIndexState()).fetch(uri).for_use().metadata.id == uri.id


def test_callable_instance_preserves_injected_state() -> None:
    """A callable object may carry its own retrieval dependencies."""

    class Retrieval:
        def __init__(self, response: FetchResult) -> None:
            self.response = response

        def __call__(self, uri: CraftUri) -> FetchResult:
            return replace(self.response, uri=uri)

    fetched = make_backend().operations.fetch(URI)
    backend = BackendOperations(fetch=Retrieval(fetched))
    assert (
        Client(BackendStub(backend, addressing=UriPrefixAddressing("csp+demo://")), MemoryIndexState())
        .fetch(fetched.uri)
        .for_use()
        .digest
        == fetched.index.default_revision_digest
    )


def test_immutable_containers_keep_capabilities_separate() -> None:
    """Creating a second backend cannot change an existing client's capabilities."""
    first = make_backend()
    client = Client(first, MemoryIndexState())
    second = BackendStub(
        operations=replace(first.operations, search_stores=lambda _: ()),
        addressing=first.addressing,
    )
    assert "stores/search" not in Dispatcher(first).methods
    assert "stores/search" in Dispatcher(second).methods
    with pytest.raises(FrozenInstanceError):
        first.operations.search_stores = second.operations.search_stores
    assert client.store_search is None
    store_search = Client(second, MemoryIndexState()).store_search
    assert store_search is not None
    assert store_search.search() == ()


def test_construction_requires_fetch() -> None:
    """The retrieval operation is a required constructor argument."""
    with pytest.raises(TypeError, match="fetch"):
        BackendOperations()


def test_backend_keeps_immutable_scheme_semantics() -> None:
    """A configured backend keeps its operation set and comparison rule together."""
    backend = make_backend()
    assert backend.addressing.store_identity is exact_store
    assert backend.addressing.store_identity(StoreUri("csp+demo://Example/Store")) == StoreUri(
        "csp+demo://Example/Store"
    )
    with pytest.raises(FrozenInstanceError):
        backend.addressing = UriPrefixAddressing("csp+other://")


def test_registration_keeps_local_policy_and_opaque_default() -> None:
    """Scheme rules travel with a trusted command without entering RPC metadata."""

    def identity(store: StoreUri) -> StoreUri:
        return StoreUri(str(store).lower()) if store.scheme == "csp+demo" else store

    registration = StdioRegistration(
        addressing=UriPrefixAddressing("csp+demo://", store_identity=identity), command=("example-backend",)
    )
    assert registration.addressing.store_identity(StoreUri("csp+demo://Example/Store")) == StoreUri(
        "csp+demo://example/store"
    )
    assert (
        StdioRegistration(
            addressing=UriPrefixAddressing("csp+demo://"), command=("example-backend",)
        ).addressing.store_identity
        is exact_store
    )
    with pytest.raises(FrozenInstanceError):
        registration.addressing = UriPrefixAddressing("csp+other://")
