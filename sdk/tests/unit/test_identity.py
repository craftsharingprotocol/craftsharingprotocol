"""Canonical identity encoding and opaque backend address validation."""

from itertools import product
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import pytest
from helpers import ID
from hypothesis import given
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri, craft_id, craft_identity, exact_store, new_craft_id


@pytest.mark.parametrize(
    "value", ["github.com/alice", "GitHub.COM/Alice", "local/0123456789ab", "id.example.com/Équipe"]
)
def test_user_uri_preserves_canonical_account_spelling(value: str) -> None:
    """Account validation does not apply backend-specific case or shorthand rules."""
    actor = UserUri(value)
    assert actor == value
    assert actor.host + "/" + actor.username == value
    adapter = TypeAdapter(UserUri)
    assert isinstance(adapter.validate_json(adapter.dump_json(actor)), UserUri)
    assert type(adapter.dump_python(actor)) is str
    assert adapter.json_schema(mode="validation") == adapter.json_schema(mode="serialization")


@pytest.mark.parametrize(
    "value",
    [
        42,
        None,
        b"host/user",
        "",
        " ",
        "alice",
        "gh:alice",
        "github:alice",
        "https://github.com/alice",
        "gh+https://ghe.example.com/alice",
        "github.com/alice\n",
        "host/account/extra",
        "host/",
        " host/alice",
        "host/a\nb",
    ],
)
def test_user_uri_rejects_invalid_accounts(value: object) -> None:
    """Portable account strings require exactly two nonempty segments."""
    with pytest.raises(InvalidDataError):
        UserUri(value)
    with pytest.raises(ValidationError):
        TypeAdapter(UserUri).validate_python(value)


@pytest.mark.parametrize("value", ["file:///srv/crafts", "https://example.com/store", "gh://alice/store"])
def test_resource_addresses_require_csp_scheme(value: str) -> None:
    """Require explicit CSP resource semantics on filesystem and network locations."""
    with pytest.raises(InvalidDataError):
        StoreUri(value)


@pytest.mark.parametrize(
    "value", ["csp+https:///store", "csp+https://host", "csp+https://user@host/store", "csp+https://host/store?x=1"]
)
def test_https_locations_reject_ambiguous_addresses(value: str) -> None:
    """Reject missing hosts and paths, credentials, and store-level queries."""
    with pytest.raises(InvalidDataError):
        StoreUri(value)


def test_https_identity_preserves_path_case_and_revision() -> None:
    """Normalize host spelling without merging case_sensitive paths or revision pins."""
    uri = CraftUri.parse(f"CSP+HTTPS://EXAMPLE.COM:8443/Team/Store#{ID}@sha256:" + "a" * 64)
    key = craft_identity(uri)
    assert str(key.store) == "csp+https://example.com:8443/Team/Store"
    assert key.store != StoreUri("csp+https://example.com:8443/team/store")
    assert key.id == uri.id
    assert key.digest == uri.digest


@pytest.mark.parametrize("scheme", ["csp+file:///", "csp+https://example.com/"])
@pytest.mark.parametrize(
    "path", ["srv/../secret", "srv/./secret", "srv/%2e%2E/secret", "srv//secret", "srv/", "a%2fb", "a%5cb", "a%00b"]
)
def test_unsafe_builtin_paths_fail_before_routing(scheme: str, path: str) -> None:
    """No trusted registration can make an ambiguous path safe to interpret."""
    with pytest.raises(InvalidDataError):
        StoreUri(scheme + path)


@pytest.mark.parametrize(
    "value",
    ["csp+https://%65xample.com/store", "csp+https://example.com./store", "csp+https://example.com:65536/store"],
)
def test_ambiguous_https_authorities_fail(value: str) -> None:
    """Reject host escapes, DNS suffix aliases and invalid ports."""
    with pytest.raises(InvalidDataError):
        StoreUri(value)


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("CSP+HTTPS://EXAMPLE.COM:443/Team/%73tore", "csp+https://example.com/Team/store"),
        ("csp+https://[2001:0DB8:0:0::1]:8443/store", "csp+https://[2001:db8::1]:8443/store"),
        ("csp+https://example.com/a%3ab", "csp+https://example.com/a%3Ab"),
    ],
)
def test_https_aliases_have_one_state_key(value: str, canonical: str) -> None:
    """Canonical spelling, hashing and equality agree before state lookup."""
    store = StoreUri(value)
    assert str(store) == canonical
    assert store == StoreUri(canonical)
    assert hash(store) == hash(StoreUri(canonical))
    assert exact_store(store) is store


def test_local_path_addresses_keep_encoded_boundaries() -> None:
    """Encode local directory names once without decoding their literal percent escapes."""
    assert str(StoreUri.from_path(Path("/srv/Team crafts%2F"))) == "csp+file:///srv/Team%20crafts%252F"


def test_comparison_keys_preserve_addresses() -> None:
    """Keys retain exact Craft IDs and revision pins while addresses remain opaque."""
    address = CraftUri.parse(f"csp+demo://Example/Store#{ID}@sha256:" + "a" * 64)

    def identity(store: StoreUri) -> StoreUri:
        return StoreUri(str(store).lower()) if store.scheme == "csp+demo" else store

    key = craft_identity(address, identity)
    assert key.store == StoreUri("csp+demo://example/store")
    assert (key.id, key.digest) == (address.id, address.digest)
    assert craft_identity(key, identity) == key
    assert exact_store(address.store) is address.store
    assert craft_identity(address) == address
    assert str(address.store) == "csp+demo://Example/Store"


def test_typeid_vector_and_generation() -> None:
    """Check a known encoding and independently decode generated UUID versions."""
    assert craft_id(ID) == ID
    sample_count = 100
    expected_uuid_version = 4
    ids = {new_craft_id() for _ in range(sample_count)}
    assert len(ids) == sample_count
    for identity in ids:
        assert craft_id(identity) == identity
        number = 0
        for letter in identity[6:]:
            number = number * 32 + "0123456789abcdefghjkmnpqrstvwxyz".index(letter)
        assert UUID(int=number).version == expected_uuid_version


@pytest.mark.parametrize(
    "identity",
    [
        "craft_00000000000000000000000000",
        "craft_8" + "0" * 25,
        "craft_" + "i" * 26,
        "craft_99280c25-c802-49fc-83e1-23123537cb54",
        ID.upper(),
        ID + "\n",
    ],
)
def test_invalid_identity(identity: str) -> None:
    """Reject noncanonical encodings, invalid alphabets, and unsupported UUID versions."""
    with pytest.raises(InvalidDataError):
        craft_id(identity)


def test_typeid_uuid_version_and_variant_bits() -> None:
    """Compare every version and variant combination against the standard UUID decoder."""
    alphabet = "0123456789abcdefghjkmnpqrstvwxyz"
    expected_version = 4
    for version, variant in product(range(16), range(4)):
        number = (version << 76) | (variant << 62)
        identity = "craft_" + "".join(alphabet[(number >> shift) & 31] for shift in range(125, -1, -5))
        if UUID(int=number).version == expected_version:
            assert craft_id(identity) == identity
        else:
            with pytest.raises(InvalidDataError):
                craft_id(identity)


@pytest.mark.parametrize("scheme", ["csp+custom+v1", "CSP+CUSTOM+V1", "Csp+Custom.V1-2"])
def test_opaque_scheme_and_pinning(scheme: str) -> None:
    """Round-trip an unknown backend scheme and pinned revision without reinterpretation."""
    value = f"{scheme}://Team/b%20c#{ID}@sha256:" + "a" * 64
    parsed = CraftUri.parse(value)
    assert str(parsed) == value
    assert parsed.store.scheme == scheme.lower()


def test_default_identity_normalizes_only_the_scheme() -> None:
    """Comparison keys unify scheme aliases without rewriting an opaque location."""
    store = StoreUri("csp+CUSTOM+V1://Team/a%2fb")
    key = exact_store(store)
    assert str(store) == "csp+CUSTOM+V1://Team/a%2fb"
    assert key == StoreUri("csp+custom+v1://Team/a%2fb")
    assert key != StoreUri("csp+custom+v1://team/a%2fb")
    assert key != StoreUri("csp+custom+v1://Team/a%2Fb")
    assert exact_store(key) is key
    assert craft_identity(CraftUri(store, ID)) == CraftUri(key, ID)


@pytest.mark.parametrize("scheme", ["", "1gh", "+gh", "gh_https", "gh%20", "égh"])
def test_invalid_scheme(scheme: str) -> None:
    """Reject scheme names outside the RFC 3986 ASCII grammar."""
    with pytest.raises(InvalidDataError):
        StoreUri(f"{scheme}://team/store")


@pytest.mark.parametrize(
    "store",
    [
        "csp+file:///tmp/crafts",
        "csp+file:///store",
        "csp+file:///a%20b/store",
        "csp+file:///",
        "csp+FILE:///Team/Crafts",
    ],
)
def test_file_address_roundtrip(store: str) -> None:
    """Preserve absolute file locations through pinned and unpinned addresses."""
    for digest in (None, "sha256:" + "a" * 64):
        address = CraftUri(StoreUri(store), ID, digest)
        assert CraftUri.parse(str(address)) == address
        assert address.store.scheme == "csp+file"


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("csp+file:/srv/crafts", "csp+file:///srv/crafts"),
        ("csp+file://localhost/srv/crafts", "csp+file:///srv/crafts"),
        ("csp+FILE://LOCALHOST/srv/Team%20Crafts", "csp+file:///srv/Team%20Crafts"),
        ("csp+file:/", "csp+file:///"),
        ("csp+file:/srv/%63rafts", "csp+file:///srv/crafts"),
        ("csp+file:/srv/a:b", "csp+file:///srv/a%3Ab"),
        ("csp+file:/srv/%c3%a9", "csp+file:///srv/%C3%A9"),
        ("csp+file:/srv/a%252fb", "csp+file:///srv/a%252fb"),
        ("csp+file://server.example/share", "csp+file://server.example/share"),
        ("csp+file://[::1]/srv/crafts", "csp+file://[::1]/srv/crafts"),
        ("csp+file://[2001:db8::1]/srv/crafts", "csp+file://[2001:db8::1]/srv/crafts"),
        ("csp+file://[::ffff:192.0.2.1]/srv/crafts", "csp+file://[::ffff:c000:201]/srv/crafts"),
        ("csp+file://[::ffff:c000:201]/srv/crafts", "csp+file://[::ffff:c000:201]/srv/crafts"),
        ("csp+file://[::FFFF:192.0.2.1]/srv/crafts", "csp+file://[::ffff:c000:201]/srv/crafts"),
        ("csp+file://[::ffff:0.0.0.0]/srv/crafts", "csp+file://[::ffff:0:0]/srv/crafts"),
        ("csp+file://[64:ff9b::192.0.2.1]/srv/crafts", "csp+file://[64:ff9b::c000:201]/srv/crafts"),
        ("csp+file://[v1.example]/srv/crafts", "csp+file://[v1.example]/srv/crafts"),
        ("csp+file:///C:/crafts", "csp+file:///C%3A/crafts"),
    ],
)
def test_file_identity_normalization(value: str, canonical: str) -> None:
    """Normalize local syntax once without conflating case, separators, or dot segments."""
    store = StoreUri(value)
    assert str(store) == canonical
    assert store == StoreUri(canonical)
    assert hash(store) == hash(StoreUri(canonical))
    assert CraftUri.parse(f"{value}#{ID}").store == store


@pytest.mark.parametrize(
    "store",
    [
        "csp+file:relative",
        "csp+file:",
        "csp+file://",
        "csp+file://localhost",
        "csp+file:////srv/crafts",
        "csp+file://user@localhost/srv/crafts",
        "csp+file://localhost:80/srv/crafts",
        "csp+file://[not-ip]/srv/crafts",
        "csp+file://[1:2:3]/srv/crafts",
        "csp+file://[::1::2]/srv/crafts",
        "csp+file://[fe80::1%25en0]/srv/crafts",
        "csp+file:///a b",
        "csp+file:///a%2",
        "csp+file:///a?x",
        "csp+file:///a\\b",
        "csp+file:///a\n",
    ],
)
def test_invalid_file_address(store: str) -> None:
    """Reject malformed shared URI syntax before selecting a backend."""
    with pytest.raises(InvalidDataError):
        StoreUri(store)


@pytest.mark.property
@given(
    scheme=st.sampled_from(["csp+custom+v1", "csp+store.local", "csp+team-store"]),
    segments=st.lists(
        st.text(st.characters(exclude_categories=("Cs",)), min_size=1, max_size=12), min_size=2, max_size=4
    ),
    digest=st.none() | st.binary(min_size=32, max_size=32).map(lambda raw: "sha256:" + raw.hex()),
)
def test_address_roundtrip_preserves_opaque_location(scheme: str, segments: list[str], digest: str | None) -> None:
    """Preserve generated opaque store locations and optional revision pins."""
    store = scheme + "://" + "/".join(quote(segment, safe="") for segment in segments)
    address = CraftUri(StoreUri(store), ID, digest)

    parsed = CraftUri.parse(str(address))

    assert parsed == address
    assert str(parsed.store) == store
    assert parsed.digest == digest


@pytest.mark.parametrize(
    "uri",
    [
        "csp+https://github.com/a/b#retry-helper",
        f"csp+https://github.com/a/b#{ID}@",
        f"csp+https://github.com/a/b?token=x#{ID}",
        f"csp+https://github.com#{ID}",
    ],
)
def test_invalid_address(uri: str) -> None:
    """Reject malformed craft address components and typed identity fragments."""
    with pytest.raises(InvalidDataError):
        CraftUri.parse(uri)
