"""Local usage policy and legacy clone bookkeeping share one registry owner."""

from dataclasses import replace

import pytest
import yaml
from csp_sdk.model.identity import StoreUri as ProtocolStoreUri

from csp.formats.store import StoreRegistration
from csp.store_uri import parse_store_input
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from csp.workspace.store_registry import StoresConfig


def registration(slug: str, **settings: object) -> StoreRegistration:
    return StoreRegistration(parse_store_input(slug), **settings)


def test_known_source_and_destination_are_independent(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    known = registration("alice/crafts", alias="personal")
    team = registration("acme/crafts", source=True, trusted=True, destination=True)
    provider.configure(known)
    provider.configure(team)
    assert provider.registrations() == (known, team)
    assert not (tmp_path / "stores").exists()


@pytest.mark.parametrize("settings", [{"trusted": True}, {"default_destination": True}])
def test_invalid_membership_does_not_replace_existing_bytes(tmp_path, settings):
    provider = StoresFileSystemProvider(tmp_path)
    provider.configure(registration("alice/crafts"))
    before = (tmp_path / "stores.yml").read_bytes()
    with pytest.raises(ValueError):
        provider.configure(registration("alice/crafts", **settings))
    assert (tmp_path / "stores.yml").read_bytes() == before


def test_reject_duplicate_alias_without_losing_existing_registry(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    provider.configure(registration("alice/crafts", alias="team"))
    before = (tmp_path / "stores.yml").read_bytes()
    with pytest.raises(ValueError, match="Duplicate store alias"):
        provider.configure(registration("acme/crafts", alias="team"))
    assert (tmp_path / "stores.yml").read_bytes() == before


def test_default_changes_preserve_other_destinations(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    first = registration("alice/crafts", destination=True, default_destination=True)
    second = registration("acme/crafts", destination=True, default_destination=True)
    provider.configure(first)
    provider.configure(second)
    assert provider.registrations() == (replace(first, default_destination=False), second)


def test_legacy_updates_and_selection_updates_preserve_each_other(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    store = StoreRegistration(parse_store_input("alice/crafts"), alias="personal")
    provider.upsert(store)
    selected = registration("alice/crafts", alias="personal", source=True, trusted=True, destination=True)
    provider.configure(selected)
    provider.upsert_all([store])
    provider.upsert(store)
    assert provider.registrations() == (selected,)


def test_an_older_stores_file_is_unsupported_and_left_unchanged(tmp_path):
    raw = (
        "schema_version: 2\nstores:\n  csp+https://github.com/alice/crafts:\n"
        "    uri: csp+https://github.com/alice/crafts\n    role: owner\n    home: true\n"
    )
    path = tmp_path / "stores.yml"
    path.write_text(raw)
    with pytest.raises(ValueError, match="schema_version 2 is unsupported"):
        StoresFileSystemProvider(tmp_path).registrations()
    assert path.read_text() == raw


def test_legacy_registration_keeps_explicit_usage_and_alias(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    selected = registration("alice/crafts", alias="team", source=True, trusted=True)
    provider.configure(selected)
    provider.upsert(StoreRegistration(selected.uri))
    assert provider.registrations() == (selected,)


@pytest.mark.parametrize(
    "stores",
    [
        {"csp+https://github.com/alice/crafts": {"uri": "csp+https://github.com/bob/crafts"}},
        {
            "csp+https://github.com/alice/crafts": {
                "uri": "csp+https://github.com/alice/crafts",
                "destination": True,
                "default_destination": True,
            },
            "csp+https://github.com/acme/crafts": {
                "uri": "csp+https://github.com/acme/crafts",
                "destination": True,
                "default_destination": True,
            },
        },
    ],
)
def test_invalid_hand_edited_registry_is_rejected(stores):
    with pytest.raises(ValueError):
        StoresConfig.parse({"schema_version": 4, "stores": stores})


@pytest.mark.parametrize("uri", ["csp+github://alice/crafts", "csp+demo://Case/Repo", "csp+gh+custom://Case/Repo"])
def test_sdk_registrations_preserve_opaque_addresses(tmp_path, uri):
    provider = StoresFileSystemProvider(tmp_path)
    selected = StoreRegistration(ProtocolStoreUri(uri), source=True, trusted=True)
    provider.configure(selected)
    assert provider.registrations() == (selected,)


@pytest.mark.parametrize("raw", ["- keep this registry\n", "null\n", "", "42\n", "broken shape\n"])
def test_configure_rejects_existing_non_mapping_registry_without_writing(tmp_path, raw):
    path = tmp_path / "stores.yml"
    path.write_text(raw)
    provider = StoresFileSystemProvider(tmp_path)
    with pytest.raises(ValueError, match="repair it before changing stores"):
        provider.configure(registration("alice/crafts"))
    assert path.read_text() == raw


def test_file_uri_aliases_update_one_canonical_registration(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    for uri in ("csp+file:/tmp/crafts", "csp+file://localhost/tmp/crafts", "csp+FILE:///tmp/%63rafts"):
        provider.configure(StoreRegistration(ProtocolStoreUri(uri), destination=True))
    selected = StoreRegistration(ProtocolStoreUri("csp+file:///tmp/crafts"), destination=True)
    assert provider.registrations() == (selected,)
    assert list(yaml.safe_load((tmp_path / "stores.yml").read_text())["stores"]) == [str(selected.uri)]


def test_legacy_mutations_preserve_distinct_opaque_registrations(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    source = StoreRegistration(ProtocolStoreUri("csp+gh+custom://Case/Repo"), alias="source", source=True, trusted=True)
    destination = StoreRegistration(
        ProtocolStoreUri("csp+gh+custom://case/repo"), alias="destination", destination=True
    )
    provider.configure(source)
    provider.configure(destination)
    clone = StoreRegistration(destination.uri)
    provider.upsert(clone)
    provider.upsert_all([clone])
    assert provider.registrations() == (source, destination)


def test_verified_alternate_migrates_legacy_settings_to_canonical_uri(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    original = StoreRegistration(parse_store_input("csp+https://github.com/Alice/Crafts"), alias="legacy")
    provider.upsert(original)
    provider.configure(StoreRegistration(original.uri, alias="legacy", source=True))
    lower = replace(original, uri=parse_store_input("csp+https://github.com/alice/crafts"), source=True)
    provider.configure(lower, resolved_from=original.uri)
    assert provider.registrations() == (lower,)


def test_selection_updates_survive_a_later_upsert(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    plain = StoreRegistration(parse_store_input("alice/crafts"), alias="team")
    provider.upsert(plain)
    selected = registration("alice/crafts", alias="team", source=True, destination=True)
    provider.configure(selected)
    provider.upsert(plain)
    assert provider.registrations() == (selected,)


def test_v4_rejects_equivalent_store_keys():
    stores = {uri: {} for uri in ("csp+file:/tmp/crafts", "csp+file://localhost/tmp/crafts")}
    with pytest.raises(ValueError, match="unique store URIs"):
        StoresConfig.parse({"schema_version": 4, "stores": stores})


def test_legacy_upserts_prefer_exact_addresses_among_opaque_case_variants(tmp_path):
    provider = StoresFileSystemProvider(tmp_path)
    selections = [
        StoreRegistration(ProtocolStoreUri(uri), alias=alias, source=True)
        for uri, alias in (("csp+gh+custom://Case/Repo", "first"), ("csp+gh+custom://case/repo", "second"))
    ]
    for selected in selections:
        provider.configure(selected)
    for selected in selections:
        provider.upsert(StoreRegistration(selected.uri))
    assert provider.registrations() == tuple(selections)
