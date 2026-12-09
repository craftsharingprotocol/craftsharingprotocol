"""Tests for stores.yml identity/URI registry loading."""

from __future__ import annotations

import pytest
import yaml

from csp.formats.store import StoreRegistration
from csp.store_uri import parse_store_input, store_location
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import config_file

_URI = parse_store_input("alice/csp-store")


def test_stores_yml_uri_key_loads(tmp_path) -> None:
    private = tmp_path / "vault"
    private.mkdir()
    (private / "stores.yml").write_text(
        "schema_version: 4\n"
        "stores:\n"
        "  csp+https://github.com/alice/work-crafts:\n"
        "    uri: csp+https://github.com/alice/work-crafts\n"
        "    alias: work\n"
    )

    (store,) = StoresFileSystemProvider(private).registrations()

    assert store_location(store.uri) == "github.com/alice/work-crafts"
    assert str(store.uri) == "csp+https://github.com/alice/work-crafts"


def test_stores_yml_rejects_empty_key(tmp_path) -> None:
    import pytest

    private = tmp_path / "vault"
    private.mkdir()
    # A key that is a YAML null or truly unparsable — use a key that starts with a slash
    # which StoreUri.parse rejects as an empty namespace segment.
    (private / "stores.yml").write_text(
        "schema_version: 4\nstores:\n  !!str '':\n    uri: csp+https://github.com/alice/work-crafts\n"
    )

    with pytest.raises(Exception):
        StoresFileSystemProvider(private).validate()


def test_read_never_overwrites_malformed_non_mapping_stores_yml(tmp_path) -> None:
    """Reading a malformed registry must never replace it with an empty registry."""
    private = tmp_path / "vault"
    private.mkdir()
    yml = private / "stores.yml"
    yml.write_text("- some\n- accidental\n- list\n")
    before = yml.read_text()

    with pytest.raises(ValueError):
        StoresFileSystemProvider(private).registrations()

    assert yml.read_text() == before


def test_stores_yml_save_writes_uri_keyed_shape(tmp_path) -> None:
    private = tmp_path / "vault"
    provider = StoresFileSystemProvider(private)

    store = StoreRegistration(parse_store_input("alice/work-crafts"), alias="work")
    provider.upsert(store)

    # raw read to assert exact wire format written by the provider
    data = yaml.safe_load((private / "stores.yml").read_text())
    assert list(data["stores"]) == ["csp+https://github.com/alice/work-crafts"]
    assert data["schema_version"] == 4
    entry = data["stores"]["csp+https://github.com/alice/work-crafts"]
    assert "uri" not in entry
    assert "role" not in entry
    assert provider.registrations() == (store,)


_RETIRED_MARKERS = [
    "schema-version: 2\nstores: {}\n",
    "schema-version: 99\nstores: {}\n",
    "schema-version: 3\nstores: {}\n",
]


@pytest.mark.parametrize("raw", _RETIRED_MARKERS)
def test_the_retired_version_marker_is_rejected_on_read_without_rewriting(tmp_path, raw: str) -> None:
    yml = tmp_path / "stores.yml"
    yml.write_text(raw)

    with pytest.raises(ValueError, match="schema-version is unsupported"):
        StoresFileSystemProvider(tmp_path).registrations()

    assert yml.read_text() == raw


def test_the_retired_version_marker_is_rejected_on_write_without_rewriting(tmp_path) -> None:
    raw = "schema-version: 2\nstores: {}\n"
    yml = tmp_path / "stores.yml"
    yml.write_text(raw)

    with pytest.raises(ValueError, match="schema-version is unsupported"):
        StoresFileSystemProvider(tmp_path).configure(StoreRegistration(_URI, source=True))

    assert yml.read_text() == raw


def test_store_list_rejects_the_retired_version_marker(tmp_path) -> None:
    from typer.testing import CliRunner

    from csp.cli import app

    yml = config_file(tmp_path, "stores.yml")
    yml.parent.mkdir(parents=True, exist_ok=True)
    yml.write_text("schema-version: 2\nstores: {}\n")

    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "--output", "json", "store", "list"])

    assert result.exit_code != 0
    assert "unsupported" in result.output
    assert yml.read_text() == "schema-version: 2\nstores: {}\n"
