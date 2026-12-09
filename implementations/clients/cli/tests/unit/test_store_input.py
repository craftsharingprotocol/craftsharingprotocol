"""Store input parsing and workspace address facets."""

from __future__ import annotations

import pytest

from csp.store_uri import (
    parse_store_input,
    store_host,
    store_location,
    store_org,
    store_slug,
)


class TestStoreInputParsing:
    @pytest.mark.parametrize(
        ("text", "scheme", "location"),
        [
            ("alice/work-crafts", "csp+https", "github.com/alice/work-crafts"),
            ("csp+https://github.com/alice/work-crafts", "csp+https", "github.com/alice/work-crafts"),
            (
                "csp+https://ghe.example.com/ServiceNow/snc-pava",
                "csp+https",
                "ghe.example.com/ServiceNow/snc-pava",
            ),
            ("csp+git+ssh://git@host/team/x.git", "csp+git+ssh", "git@host/team/x.git"),
            ("csp+custom://crafts.example.com/x", "csp+custom", "crafts.example.com/x"),
            ("csp+s3://bucket/prefix", "csp+s3", "bucket/prefix"),
        ],
    )
    def test_parse_fields(self, text: str, scheme: str, location: str) -> None:
        uri = parse_store_input(text)
        assert uri.scheme == scheme
        assert store_location(uri) == location

    def test_bare_slug_with_dot_in_owner_keeps_default_github_host(self) -> None:
        assert str(parse_store_input("alice.smith/store")) == "csp+https://github.com/alice.smith/store"

    @pytest.mark.parametrize(
        ("text", "canonical"),
        [
            ("alice/work-crafts", "csp+https://github.com/alice/work-crafts"),  # bare slug normalizes
            ("csp+https://github.com/alice/work-crafts", "csp+https://github.com/alice/work-crafts"),
            ("csp+https://ghe.example.com/ServiceNow/snc-pava", "csp+https://ghe.example.com/ServiceNow/snc-pava"),
            ("csp+https://ghe.example.com/ServiceNow/snc-pava", "csp+https://ghe.example.com/ServiceNow/snc-pava"),
            ("csp+git+ssh://git@host/x.git", "csp+git+ssh://git@host/x.git"),
            ("csp+s3://bucket/prefix", "csp+s3://bucket/prefix"),
        ],
    )
    def test_str_round_trip(self, text: str, canonical: str) -> None:
        assert str(parse_store_input(text)) == canonical
        # parsing the canonical form is idempotent
        assert str(parse_store_input(canonical)) == canonical

    @pytest.mark.parametrize("bad", ["", "   ", "://nope", "gh:"])
    def test_parse_rejects_malformed(self, bad: str) -> None:
        with pytest.raises(ValueError):
            parse_store_input(bad)

    @pytest.mark.parametrize(
        "uri",
        [
            "gh://alice/store",
            "github:alice/store",
            "gh+https://code.example.com/alice/store",
            "gh+ssh://git@code.example.com/alice/store",
            "file:///srv/crafts",
            "https://example.com/crafts",
        ],
    )
    def test_resource_addresses_require_csp_schemes(self, uri: str) -> None:
        with pytest.raises(ValueError, match="StoreUri"):
            parse_store_input(uri)

    def test_frozen(self) -> None:
        uri = parse_store_input("alice/x")
        with pytest.raises(Exception):
            uri.scheme = "s3"  # type: ignore[misc]


class TestStoreAddressFacets:
    def test_store_uri_org_github(self) -> None:
        assert store_org(parse_store_input("alice/work")) == "alice"
        assert store_org(parse_store_input("csp+https://github.com/servicenow/csp-analytics")) == "servicenow"

    def test_store_uri_org_ghe(self) -> None:
        assert store_org(parse_store_input("csp+https://ghe.example.com/ServiceNow/snc-pava")) == "ServiceNow"
        assert store_org(parse_store_input("csp+https://ghe.example.com/ServiceNow/snc-pava")) == "ServiceNow"

    @pytest.mark.parametrize("uri", ["csp+s3://bucket/prefix", "csp+git+ssh://git@host/x.git", "csp+custom://h/x"])
    def test_store_uri_org_none_for_non_github(self, uri: str) -> None:
        assert store_org(parse_store_input(uri)) is None

    def test_store_uri_fs_location_prefixes_default_host(self) -> None:
        assert store_location(parse_store_input("alice/work")) == "github.com/alice/work"

    def test_store_uri_fs_location_unchanged_for_explicit_host(self) -> None:
        # location already carries the host as its first segment for these schemes.
        assert (
            store_location(parse_store_input("csp+https://ghe.example.com/ServiceNow/snc-pava"))
            == "ghe.example.com/ServiceNow/snc-pava"
        )
        assert store_location(parse_store_input("csp+s3://bucket/prefix")) == "bucket/prefix"

    @pytest.mark.parametrize(
        ("uri", "host"),
        [("csp+s3://bucket/prefix", "bucket"), ("csp+git+ssh://git@host/x.git", "host"), ("csp+custom://h/x", "h")],
    )
    def test_store_uri_host_for_non_github(self, uri: str, host: str) -> None:
        parsed = parse_store_input(uri)
        assert store_org(parsed) is None
        assert store_host(parsed) == host

    def test_store_uri_non_github_equality_is_case_sensitive(self) -> None:
        # Non-gh schemes have no case-insensitivity guarantee, so their locations
        # must not be case-folded for equality.
        a = parse_store_input("csp+s3://Bucket/Prefix")
        b = parse_store_input("csp+s3://bucket/prefix")
        assert a != b

    def test_host_and_slug_github_com(self) -> None:

        u = parse_store_input("dev/fde-forge-csp")
        assert store_host(u) == "github.com"
        assert store_slug(u) == "dev/fde-forge-csp"

    def test_host_and_slug_enterprise_https(self) -> None:

        u = parse_store_input("csp+https://ghe.example.com/dev/fde-forge-csp")
        assert store_host(u) == "ghe.example.com"
        assert store_slug(u) == "dev/fde-forge-csp"

    def test_host_strips_ssh_userinfo(self) -> None:

        u = parse_store_input("csp+git+ssh://git@ghe.example.com/dev/fde-forge-csp")
        assert store_host(u) == "ghe.example.com"
        assert store_slug(u) == "dev/fde-forge-csp"
