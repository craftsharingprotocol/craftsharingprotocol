"""Backend address policies work without universal host or location assumptions."""

from dataclasses import FrozenInstanceError

import pytest

from csp_sdk.backend import BackendAddressing, StoreAddressing, StoreSearchRequest, UriPrefixAddressing, addressing
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import StoreUri


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "169.254.169.254", "10.0.0.1", "8.8.8.8", "[::1]", "localhost", "app.internal"]
)
def test_sensitive_host_requires_explicit_registration(host: str) -> None:
    """A location cannot turn a generic HTTPS registration into local network access."""
    store = StoreUri(f"csp+https://{host}/store")
    with pytest.raises(OperationError):
        UriPrefixAddressing("csp+https://").validate_store(store)
    UriPrefixAddressing(f"csp+https://{host}/").validate_store(store)


@pytest.mark.parametrize(
    "scheme", ["csp+servicenow", "csp+s3", "csp+startup-name", "csp+openai", "csp+gitlab", "csp+github"]
)
def test_custom_schemes_keep_opaque_locations(scheme: str) -> None:
    """Third-party schemes require no SDK-specific routing code."""
    policy: BackendAddressing = UriPrefixAddressing(f"{scheme}://")
    store = StoreUri(f"{scheme}://Account/Store")
    policy.validate_store(store)
    assert policy.store_identity(store) == store
    with pytest.raises(OperationError) as failure:
        policy.validate_store(StoreUri("csp+other://account/store"))
    assert failure.value.reason == "backend_scope_mismatch"


@pytest.mark.parametrize("schemes", [(), ("UPPER",), ("bad:",), ("",), ({"csp+demo"},), (None,)])
def test_invalid_scheme_declarations_fail(schemes: tuple[str, ...]) -> None:
    """Empty declarations and invalid scheme values fail at construction."""
    with pytest.raises(ValueError, match="one or more canonical URI prefixes"):
        UriPrefixAddressing(*schemes)


def test_policy_supports_several_schemes_and_stays_immutable() -> None:
    """One local policy can describe multiple address forms."""
    policy = UriPrefixAddressing("csp+demo://", "csp+demo+https://", "csp+demo://")
    assert policy.schemes == frozenset({"csp+demo", "csp+demo+https"})
    policy.validate_store(StoreUri("csp+demo://owner/store"))
    policy.validate_store(StoreUri("csp+demo+https://host/owner/store"))
    with pytest.raises(FrozenInstanceError):
        policy.schemes = frozenset({"other"})


def test_exact_store_scopes_preserve_boundaries() -> None:
    """An exact root permits local URI aliases without granting neighboring stores."""
    store = StoreUri("csp+file:///srv/team")
    policy: BackendAddressing = StoreAddressing(store)
    policy.validate_store(StoreUri("csp+FILE://LOCALHOST/srv/team"))
    assert policy.schemes == frozenset({"csp+file"})
    assert addressing.in_scope(store, policy.scope)
    for other in ("csp+file:///srv/team/child", "csp+file:///srv/teams", "csp+demo://srv/team"):
        with pytest.raises(OperationError) as failure:
            policy.validate_store(StoreUri(other))
        assert failure.value.reason == "backend_scope_mismatch"
        assert not addressing.in_scope(StoreUri(other), policy.scope)


def test_exact_store_scopes_compare_only_the_scheme_without_case() -> None:
    """An opaque store's location stays case_sensitive under an exact registration."""
    policy = StoreAddressing(StoreUri("csp+DEMO://Team/Store"))
    store = StoreUri("csp+demo://Team/Store")
    policy.validate_store(store)
    assert addressing.in_scope(store, policy.scope)
    assert addressing.scopes_overlap(StoreUri("csp+DEMO://Team/Store"), "csp+demo://Team/")
    for value in ("csp+demo://team/Store", "csp+demo://Team/store", "csp+demo://Team/Store/child"):
        other = StoreUri(value)
        with pytest.raises(OperationError):
            policy.validate_store(other)
        assert not addressing.in_scope(other, policy.scope)


@pytest.mark.parametrize("stores", [(), ("csp+file:///srv/team",), (None,)])
def test_exact_store_scopes_require_store_uris(stores: tuple[StoreUri, ...]) -> None:
    """Reject an empty registration and untyped locations before routing."""
    with pytest.raises(ValueError, match="one or more StoreUris"):
        StoreAddressing(*stores)


def test_https_scopes_accept_ipv6_ports_and_preserve_path_boundaries() -> None:
    """Route an IPv6 HTTPS location without widening its case_sensitive directory scope."""
    prefix = "csp+https://[::1]:8443/Team/"
    policy = UriPrefixAddressing(prefix)
    policy.validate_store(StoreUri(prefix + "Store"))
    assert StoreSearchRequest(store_uri_prefix=prefix).store_uri_prefix == prefix
    for value in ("csp+https://[::1]:8443/Teams/Store", "csp+https://[::1]:8443/team/Store"):
        with pytest.raises(OperationError) as error:
            policy.validate_store(StoreUri(value))
        assert error.value.reason == "backend_scope_mismatch"


def test_https_prefixes_normalize_host_case_without_folding_paths() -> None:
    """HTTPS authorities ignore case while prefix paths preserve it."""
    policy = UriPrefixAddressing("csp+https://Crafts.Example.com/Team/")
    for value in ("csp+https://CRAFTS.EXAMPLE.COM/Team", "csp+https://CRAFTS.EXAMPLE.COM/Team/Store"):
        policy.validate_store(StoreUri(value))
    for value in ("csp+https://crafts.example.com/team/Store", "csp+https://crafts.example.com/Teams/Store"):
        with pytest.raises(OperationError):
            policy.validate_store(StoreUri(value))


def test_remote_files_require_an_explicit_host_registration() -> None:
    """A broad file registration cannot initiate remote filesystem access."""
    store = StoreUri("csp+file://server.example/share/store")
    with pytest.raises(OperationError):
        UriPrefixAddressing("csp+file://").validate_store(store)
    UriPrefixAddressing("csp+file://server.example/share/").validate_store(store)
    with pytest.raises(OperationError):
        UriPrefixAddressing("csp+file://other.example/share/").validate_store(store)


@pytest.mark.parametrize(
    "prefix", ["csp+file:///srv/../", "csp+https://example.com/srv/%2e%2e/", "csp+https://example.com/srv//"]
)
def test_ambiguous_registration_paths_fail(prefix: str) -> None:
    """Registration validation applies the same path rules as resource addresses."""
    with pytest.raises(ValueError, match="URI prefix"):
        UriPrefixAddressing(prefix)


@pytest.mark.parametrize("prefix", ["csp+file:///srv/crafts/", "csp+https://example.com/team/crafts/"])
def test_uri_prefix_includes_its_root_without_neighboring_stores(prefix: str) -> None:
    """A directory prefix covers its own store and descendants with one path boundary."""
    policy = UriPrefixAddressing(prefix)
    for value in (prefix.removesuffix("/"), prefix + "child"):
        store = StoreUri(value)
        policy.validate_store(store)
        assert addressing.in_scope(store, policy.scope)
    with pytest.raises(OperationError):
        policy.validate_store(StoreUri(prefix.removesuffix("/") + "-other"))
    assert addressing.scopes_overlap(prefix.removesuffix("/") + "/child/", next(iter(policy.uri_prefixes)))


@pytest.mark.parametrize(
    "prefix",
    ["csp+https", "https://example.com/", "csp+https://example.com/store", "csp+https:///team/", "csp+file:///srv/\n"],
)
def test_uri_prefixes_require_csp_schemes_and_path_boundaries(prefix: str) -> None:
    """Malformed prefixes fail before a backend can be started."""
    with pytest.raises(ValueError, match="URI prefix"):
        UriPrefixAddressing(prefix)
