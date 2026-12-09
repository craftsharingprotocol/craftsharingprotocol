"""CSP HTTPS repository addresses and configured GitHub hosts."""

from typing import TYPE_CHECKING

import pytest
from csp_sdk.backend.addressing import in_scope
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import StoreUri

from csp_backend_github.addressing import GitHubAddressing, GitHubLocation, store_identity

if TYPE_CHECKING:
    from csp_sdk.backend import BackendAddressing


@pytest.mark.parametrize("host", ["", "https://github.com", "code.example/path", frozenset({"github.com"})])
def test_invalid_host_declarations_fail(host: str) -> None:
    """Host configuration accepts names without URI syntax or collection wrappers."""
    with pytest.raises(ValueError, match="GitHub"):
        GitHubAddressing(host)


@pytest.mark.parametrize(
    ("address", "host", "key"),
    [
        ("CSP+HTTPS://github.com/Alice/Store", "github.com", "csp+https://github.com/alice/store"),
        ("csp+https://github.com/Alice/Store", "github.com", "csp+https://github.com/alice/store"),
        ("csp+https://GITHUB.com/Alice/Store", "github.com", "csp+https://github.com/alice/store"),
        ("Csp+HTTPS://CODE.example/Alice/Store", "code.example", "csp+https://code.example/alice/store"),
        ("csp+https://CODE.example/Alice/Store", "code.example", "csp+https://code.example/alice/store"),
    ],
)
def test_supported_combinations(address: str, host: str, key: str) -> None:
    """One policy maps both address forms to the configured host and stable identity."""
    policy = GitHubAddressing("GitHub.com", "CODE.example")
    contract: BackendAddressing = policy
    store = StoreUri(address)
    contract.validate_store(store)
    assert policy.parse(store).host == host
    assert str(contract.store_identity(store)) == key
    assert contract.store_identity(contract.store_identity(store)) == contract.store_identity(store)
    assert in_scope(contract.store_identity(store), contract.scope)
    assert str(store) == f"csp+https://{host}/Alice/Store"


def test_scope_contains_each_configured_host_root() -> None:
    """Canonical identities place GitHub.com under the shortcut and other hosts under their own roots."""
    assert GitHubAddressing("github.com", "code.example").scope == frozenset(
        {"csp+https://github.com/", "csp+https://code.example/"}
    )


@pytest.mark.parametrize(
    ("address", "reason"),
    [
        ("csp+https://other.example/alice/store", "backend_scope_mismatch"),
        ("csp+other://alice/store", "backend_scope_mismatch"),
        ("csp+https://github.com/alice/store/extra", "invalid_store_uri"),
    ],
)
def test_invalid_or_unconfigured_locations(address: str, reason: str) -> None:
    """Unsupported scope and malformed GitHub locations remain distinct failures."""
    with pytest.raises(OperationError) as error:
        GitHubAddressing().validate_store(StoreUri(address))
    assert error.value.reason == reason


def test_enterprise_only_configuration_excludes_shortcut() -> None:
    """Enabling an enterprise host does not implicitly enable GitHub.com."""
    policy = GitHubAddressing("code.example")
    assert policy.schemes == frozenset({"csp+https"})
    with pytest.raises(OperationError, match="unsupported"):
        policy.validate_store(StoreUri("csp+https://github.com/alice/store"))
    assert policy.store_search_prefix("code.example", "csp+https://code.") == "csp+https://code.example/"
    assert store_identity(StoreUri("csp+s3://Bucket/Prefix")) == StoreUri("csp+s3://Bucket/Prefix")


def test_store_search_prefix_uses_selected_host() -> None:
    """Each backend connection translates only its own host's selected prefix."""
    policy = GitHubAddressing("github.com", "code.example", "other.example")
    assert policy.store_search_prefix("code.example", None) is None
    assert policy.store_search_prefix("github.com", "csp+https://github.com/alice/") == "csp+https://github.com/alice/"
    assert (
        policy.store_search_prefix("code.example", "csp+https://code.example/alice/")
        == "csp+https://code.example/alice/"
    )
    assert policy.store_search_prefix("code.example", "csp+https://") == "csp+https://code.example/"
    with pytest.raises(OperationError, match="unsupported"):
        policy.store_search_prefix("code.example", "csp+https://unknown.example/")


@pytest.mark.parametrize(
    ("host", "root"),
    [
        ("github.com", "csp+https://github.com/"),
        ("code.example", "csp+https://code.example/"),
    ],
)
def test_store_search_roots_match_repository_addresses(host: str, root: str) -> None:
    """Store search prefixes and repository rendering use the same address forms."""
    policy = GitHubAddressing("GitHub.com", "CODE.example", "github.com")
    assert policy.hosts == frozenset({"github.com", "code.example"})
    assert policy.root(host) == root
    assert str(GitHubLocation(host, "alice/store").uri()) == root + "alice/store"


def test_store_search_root_rejects_unconfigured_hosts() -> None:
    """Prefix rendering cannot admit an unconfigured host."""
    with pytest.raises(OperationError) as error:
        GitHubAddressing("code.example").root("other.example")
    assert error.value.reason == "backend_scope_mismatch"


@pytest.mark.parametrize("prefix", ["gh://", "gh+https://code.example/", "csp+http://code.example/"])
def test_store_search_prefix_rejects_unsupported_schemes(prefix: str) -> None:
    """Search prefixes must use the backend's CSP HTTPS scheme."""
    with pytest.raises(OperationError) as error:
        GitHubAddressing("code.example").store_search_prefix("code.example", prefix)
    assert error.value.reason == "backend_scope_mismatch"
