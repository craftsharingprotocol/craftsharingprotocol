"""Isolated backend fixtures and bounded property-test profiles."""

import pytest
from csp_sdk.client import Client, MemoryIndexState
from helpers import BackendSetup, ConsumerSetup, make_backend
from hypothesis import settings

settings.register_profile(
    "regular", max_examples=100, derandomize=True, deadline=None, print_blob=True, suppress_health_check=()
)
settings.register_profile(
    "properties",
    parent=settings.get_profile("default"),
    max_examples=1000,
    derandomize=False,
    deadline=None,
    print_blob=True,
)
settings.load_profile("regular")


@pytest.fixture
def setup_backend() -> BackendSetup:
    """Provide fresh Git objects and factory-composed backend."""
    return make_backend()


@pytest.fixture(params=["direct", "client"])
def consumer(setup_backend: BackendSetup, request: pytest.FixtureRequest) -> ConsumerSetup:
    """Exercise identical contracts through direct operations and the verified client."""
    api, backend = setup_backend
    target = backend.operations if request.param == "direct" else Client(backend, MemoryIndexState())
    return api, backend, target
