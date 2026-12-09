"""Portable environment structure agrees across exported schemas and runtime parsing."""

import json
from pathlib import Path

import pytest
from helpers import valid_metadata
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from csp_sdk.model._metadata import Environment, Metadata
from csp_sdk.model.schemas import document_schema

PORTABLE = json.loads(
    (Path(__file__).resolve().parents[3] / "specification/spec/schemas/evidence.schema.json").read_text()
)["$defs"]["Environment"]


def constraints(value: object) -> object:
    """Compare structural rules independently of documentation annotations."""
    if isinstance(value, dict):
        return {key: constraints(item) for key, item in value.items() if key not in {"title", "description"}}
    if isinstance(value, list):
        return [constraints(item) for item in value]
    return value


def test_environment_schema_matches_portable_definition() -> None:
    """Known fields, scalar arrays, and nonempty observations have one portable contract."""
    assert constraints(TypeAdapter(Environment).json_schema()) == constraints(PORTABLE)


@pytest.mark.parametrize("field", ["csp.client.name", "csp.client.version"])
def test_exported_craft_schema_requires_provenance_client_fields(field: str) -> None:
    """Require both client attributes for provenance events."""
    document = valid_metadata()
    validator = Draft202012Validator(document_schema("craft_metadata"))
    assert validator.is_valid(document)
    del document["provenance"][0]["environment"][field]
    assert not validator.is_valid(document)


@pytest.mark.parametrize(
    ("observed", "valid"),
    [
        ({"org.acme.build.id": "123"}, True),
        ({"org.acme.accelerator.count": 0}, True),
        ({"org.acme.cache.enabled": False}, True),
        ({"org.acme.cache.enabled": [True, False]}, True),
        ({"org.acme.metrics": [1, 2.5]}, True),
        ({"org.acme.platforms": ["linux", "darwin"]}, True),
        ({"org.acme.empty": [], "org.acme.build.id": "123"}, True),
        ({"org.acme.empty": "", "org.acme.build.id": "123"}, True),
        ({}, False),
        ({"org.acme.empty": []}, False),
        ({"org.acme.empty": ""}, False),
        ({"org.acme.config": {"cache": True}}, False),
        ({"org.acme.values": [True, 1]}, False),
        ({"org.acme.values": ["linux", 1]}, False),
        ({"org.acme.values": [[1]]}, False),
        ({"org.acme.empty": None}, False),
    ],
)
def test_environment_boundaries(observed: dict, *, valid: bool) -> None:
    """Reject structural failures before an authoring tool submits the metadata."""
    assert Draft202012Validator(PORTABLE).is_valid(observed) is valid
    document = valid_metadata()
    document["evidence"] = [{"summary": "Observed", "environment": observed}]
    assert Draft202012Validator(document_schema("craft_metadata")).is_valid(document) is valid
    if valid:
        assert Metadata.model_validate(document).evidence[0].environment == observed
    else:
        with pytest.raises(ValidationError):
            Metadata.model_validate(document)


@pytest.mark.parametrize("key", PORTABLE["properties"])
@pytest.mark.parametrize("invalid", [1, True, [], {}])
def test_standard_environment_attributes_require_strings(key: str, invalid: object) -> None:
    """Every published standard attribute keeps its declared value type."""
    observed = {key: invalid}
    assert not Draft202012Validator(PORTABLE).is_valid(observed)
    assert not Draft202012Validator(TypeAdapter(Environment).json_schema()).is_valid(observed)
    with pytest.raises(ValidationError):
        TypeAdapter(Environment).validate_python(observed)


@pytest.mark.parametrize("name", PORTABLE["properties"]["csp.client.name"].get("enum", ["sdk", "Acme Workbench"]))
def test_declared_client_names_are_preserved(name: str) -> None:
    """Schema export preserves client names accepted by the portable contract."""
    observed = {"csp.client.name": name}
    assert TypeAdapter(Environment).validate_python(observed) == observed
    assert Draft202012Validator(TypeAdapter(Environment).json_schema()).is_valid(observed)


def test_environment_schema_edits_do_not_change_runtime_or_other_schemas() -> None:
    """A schema consumer cannot mutate standard attributes or runtime validation."""
    schema = document_schema("craft_metadata")
    schema["$defs"]["Provenance"]["properties"]["environment"]["properties"].clear()
    assert constraints(TypeAdapter(Environment).json_schema()) == constraints(PORTABLE)
    with pytest.raises(ValidationError):
        TypeAdapter(Environment).validate_python({"os.type": 123})


def test_attribute_namespace_validation_remains_semantic() -> None:
    """Structural schemas do not grant permission to define CSP attributes."""
    observed = {"csp.undeclared": "value"}
    assert Draft202012Validator(PORTABLE).is_valid(observed)
    assert Draft202012Validator(TypeAdapter(Environment).json_schema()).is_valid(observed)
    with pytest.raises(ValidationError, match="unknown CSP environment attribute"):
        TypeAdapter(Environment).validate_python(observed)
