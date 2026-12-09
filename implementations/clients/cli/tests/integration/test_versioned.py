"""Tests for VersionedModel migration and file-load logic."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Literal

import pytest
import yaml
from pydantic import Field, ValidationError

from csp.formats.versioned import VersionedModel

# ---------------------------------------------------------------------------
# Minimal fixture models
#
# Breaking changes between versions:
#   v1 → v2  field rename: "handle" → "name"
#   v2 → v3  new required field "slug" derived from "name"; Pydantic cannot
#            fill it because there is no default
# ---------------------------------------------------------------------------


def _load(cls: type, path: Path):  # type: ignore[type-arg]
    """Load a fixture model from a YAML file."""
    return cls.parse(yaml.safe_load(path.read_text()))


class ProtocolFileV1(VersionedModel):
    schema_version: Literal[1] = Field(default=1, alias="schema_version")
    _CURRENT_VERSION: ClassVar[int] = 1
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {}
    handle: str


def _v1_to_v2(v1: ProtocolFileV1) -> dict:
    return {"schema_version": 2, "name": v1.handle}


class ProtocolFileV2(VersionedModel):
    """Current version 2. Breaking change from v1: 'handle' was renamed to 'name'."""

    schema_version: Literal[2] = Field(default=2, alias="schema_version")
    _CURRENT_VERSION: ClassVar[int] = 2
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {
        1: (ProtocolFileV1, _v1_to_v2),
    }
    name: str


def _v2_to_v3(v2: ProtocolFileV2) -> dict:
    return {"schema_version": 3, "name": v2.name, "slug": v2.name.lower().replace(" ", "-")}


class ProtocolFileV3(VersionedModel):
    """Current version 3. Breaking change from v2: adds required 'slug' field, without default."""

    schema_version: Literal[3] = Field(default=3, alias="schema_version")
    _CURRENT_VERSION: ClassVar[int] = 3
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {
        1: (ProtocolFileV1, _v1_to_v2),
        2: (ProtocolFileV2, _v2_to_v3),
    }
    name: str
    slug: str


class AdditiveFileV1(VersionedModel):
    schema_version: Literal[1] = Field(default=1, alias="schema_version")
    _CURRENT_VERSION: ClassVar[int] = 1
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {}
    name: str


class AdditiveFileV2(VersionedModel):
    """AdditiveFileV1 with an optional 'tags' field added.

    Adding an optional field with a default does not require a version bump;
    Pydantic fills it in transparently for files that predate the field.
    """

    schema_version: Literal[1] = Field(default=1, alias="schema_version")
    _CURRENT_VERSION: ClassVar[int] = 1
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {}
    name: str
    tags: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# VersionedModel.parse / _bind
# ---------------------------------------------------------------------------


def test_load_current_version(tmp_path: Path) -> None:
    p = tmp_path / "protocol.yml"
    p.write_text("schema_version: 2\nname: gadget\n")
    protocol = _load(ProtocolFileV2, p)
    assert protocol.name == "gadget"
    assert protocol.schema_version == 2


def test_load_migrates_v1_to_v2(tmp_path: Path) -> None:
    p = tmp_path / "protocol.yml"
    p.write_text("schema_version: 1\nhandle: gadget\n")
    protocol = _load(ProtocolFileV2, p)
    assert protocol.name == "gadget"
    assert protocol.schema_version == 2


def test_load_missing_version_treated_as_oldest_known(tmp_path: Path) -> None:
    """A file with no schema_version key predates the key itself, so it must be treated
    as the oldest version this class can migrate from -- not as already current. Written
    in the v1 shape ("handle"); if it were mistakenly treated as current it would fail
    validation outright (v2 requires "name", not "handle")."""
    p = tmp_path / "protocol.yml"
    p.write_text("handle: gadget\n")  # no schema_version key
    protocol = _load(ProtocolFileV2, p)
    assert protocol.name == "gadget"
    assert protocol.schema_version == 2


def test_load_missing_version_with_no_migrations_treated_as_current(tmp_path: Path) -> None:
    """A class with no registered migrations has no "oldest known" version to fall back
    to, so a missing key still defaults to current -- the pre-existing, correct behavior
    for single-version formats."""
    p = tmp_path / "additive.yml"
    p.write_text("name: gadget\n")  # no schema_version key
    additive = _load(AdditiveFileV1, p)
    assert additive.name == "gadget"
    assert additive.schema_version == 1


def test_load_migrates_v1_to_v3_in_two_hops(tmp_path: Path) -> None:
    p = tmp_path / "protocol.yml"
    p.write_text("schema_version: 1\nhandle: My Gadget\n")
    protocol = _load(ProtocolFileV3, p)
    assert protocol.name == "My Gadget"
    assert protocol.slug == "my-gadget"
    assert protocol.schema_version == 3


def test_load_migrates_v2_to_v3(tmp_path: Path) -> None:
    p = tmp_path / "protocol.yml"
    p.write_text("schema_version: 2\nname: My Gadget\n")
    protocol = _load(ProtocolFileV3, p)
    assert protocol.name == "My Gadget"
    assert protocol.slug == "my-gadget"
    assert protocol.schema_version == 3


def test_load_raises_on_future_version(tmp_path: Path) -> None:
    p = tmp_path / "protocol.yml"
    p.write_text("schema_version: 99\nname: gadget\n")
    with pytest.raises(ValueError, match="Upgrade the CSP CLI"):
        _load(ProtocolFileV2, p)


def test_load_raises_validation_error_on_missing_required_field(tmp_path: Path) -> None:
    p = tmp_path / "protocol.yml"
    p.write_text("schema_version: 2\n")  # missing "name"
    with pytest.raises(ValidationError):
        _load(ProtocolFileV2, p)


def test_load_optional_field_filled_by_pydantic_no_migration(tmp_path: Path) -> None:
    """Additive optional fields with defaults need no version bump: Pydantic fills them in."""
    p = tmp_path / "additive.yml"
    # File written before "tags" existed — no "tags" key, still at schema_version 1.
    p.write_text("schema_version: 1\nname: gadget\n")
    additive = _load(AdditiveFileV2, p)
    assert additive.schema_version == 1
    assert additive.tags == []


def test_load_optional_field_respected_when_present(tmp_path: Path) -> None:
    """When an optional field is already in the file, Pydantic uses the stored value."""
    p = tmp_path / "additive.yml"
    p.write_text("schema_version: 1\nname: gadget\ntags: [a, b]\n")
    additive = _load(AdditiveFileV2, p)
    assert additive.tags == ["a", "b"]
