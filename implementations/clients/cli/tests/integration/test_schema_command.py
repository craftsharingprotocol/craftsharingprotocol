"""Tests for SDK document JSON Schema inspection."""

from __future__ import annotations

import json

import pytest
from csp_sdk.model.schemas import document_schema
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from csp.cli import app

runner = CliRunner()

SCHEMAS = ("craft_metadata", "store_metadata")


def test_schema_no_arguments_shows_help() -> None:
    result = runner.invoke(app, ["schema"])
    assert result.exit_code == 0
    assert "\nUsage\n" in result.output
    assert "list" in result.output
    assert "get" in result.output


def test_schema_list() -> None:
    result = runner.invoke(app, ["schema", "list"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == list(SCHEMAS)


@pytest.mark.parametrize("name", SCHEMAS)
def test_schema_matches_sdk_validator(name: str) -> None:
    result = runner.invoke(app, ["schema", "get", name])
    assert result.exit_code == 0
    schema = json.loads(result.stdout)
    Draft202012Validator.check_schema(schema)
    assert schema == document_schema(name)


def test_schema_all_matches_individual_schemas() -> None:
    result = runner.invoke(app, ["schema", "get", "--all-schemas"])
    assert result.exit_code == 0
    schemas = json.loads(result.stdout)
    assert set(schemas) == set(SCHEMAS)
    for name, schema in schemas.items():
        single = runner.invoke(app, ["schema", "get", name])
        assert single.exit_code == 0
        assert schema == json.loads(single.stdout)


@pytest.mark.parametrize(
    "name",
    [
        "CraftMetadataDef",
        "CraftDef",
        "ProjectStatus",
        "ImportInput",
        "Workspace",
        "PROFILE_MD_FILE",
        "craft_index",
        "craft-manifest",
        "craft-summary",
        "unknown",
    ],
)
def test_schema_unsupported_name_exits_1(name: str) -> None:
    result = runner.invoke(app, ["schema", "get", name])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert f'"{name}" is not a recognised schema name' in result.stderr


@pytest.mark.parametrize("args", [[], ["craft_metadata", "--all-schemas"], ["unknown", "--all-schemas"]])
def test_schema_get_requires_name_or_all(args: list[str]) -> None:
    result = runner.invoke(app, ["schema", "get", *args])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Provide either NAME or --all-schemas." in result.stderr


def test_store_schema_validates_document_and_nested_constraints() -> None:
    result = runner.invoke(app, ["schema", "get", "store_metadata"])
    assert result.exit_code == 0
    validator = Draft202012Validator(json.loads(result.stdout))
    document = {
        "csp_spec": "0.19.0",
        "uri": "csp+https://github.com/alice/crafts",
        "name": "alice-crafts",
        "description": "Reusable procedures",
        "guidelines": "Include reproducible evidence.",
        "tags": ["reliability"],
        "curator": {"uri": "github.com/alice", "email": "alice@example.com"},
    }
    validator.validate(document)
    document["curator"]["email"] = "invalid"
    assert not validator.is_valid(document)
    document["curator"]["email"] = "alice@example.com"
    document["curator"]["unknown"] = True
    assert not validator.is_valid(document)


def test_metadata_schema_uses_document_fields() -> None:
    result = runner.invoke(app, ["schema", "get", "craft_metadata"])
    assert result.exit_code == 0
    schema = json.loads(result.stdout)
    assert {"csp_spec", "id", "name", "kinds", "provenance"} <= set(schema["required"])
    assert "applicability_contexts" not in schema["required"]
    assert "raw" not in schema["properties"]
    assert "applicability-contexts" not in schema["properties"]
