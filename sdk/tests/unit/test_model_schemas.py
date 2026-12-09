"""Public schema inspection preserves document constraints and detached values."""

import pytest
from helpers import valid_metadata
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from csp_sdk.model import DateTime
from csp_sdk.model.schemas import document_schema, schema_names


def test_metadata_schema_checks_authored_document_fields() -> None:
    """Schemas accept undeclared top-level fields and reject undeclared nested fields."""
    schema = document_schema("craft_metadata")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    document = valid_metadata()
    validator.validate(document)
    document["unknown"] = True
    validator.validate(document)
    document["provenance"][0]["unknown"] = True
    assert not validator.is_valid(document)
    assert "raw" not in schema["properties"]


def test_store_schema_checks_nested_curator_constraints() -> None:
    """Schema consumers see the same nested account requirements as store parsing."""
    schema = document_schema("store_metadata")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    document = {
        "csp_spec": "0.19.0",
        "uri": "csp+demo://example/store",
        "name": "team-crafts",
        "description": "Reusable procedures",
        "guidelines": "Include reproducible evidence.",
        "tags": [],
        "curator": {"uri": "example.com/alice", "email": "alice@example.com"},
    }
    validator.validate(document)
    document["curator"]["email"] = "invalid"
    assert not validator.is_valid(document)


def test_schema_names_and_unknown_document() -> None:
    """Unknown names fail without falling back to another document's schema."""
    assert schema_names() == ("craft_metadata", "store_metadata")
    with pytest.raises(KeyError, match="unknown"):
        document_schema("unknown")


def test_schema_edits_do_not_affect_later_callers() -> None:
    """A caller cannot alter the schema returned to another integration."""
    document_schema("craft_metadata")["properties"].clear()
    assert "id" in document_schema("craft_metadata")["properties"]


def test_public_datetime_validates_calendar_and_precision() -> None:
    """The annotation validates real UTC millisecond timestamps."""
    adapter = TypeAdapter(DateTime)
    assert adapter.validate_python("2026-11-08T18:30:00.000Z") == "2026-11-08T18:30:00.000Z"
    for invalid in ("2026-02-30T18:30:00.000Z", "2026-11-08", "2026-11-08T18:30:00Z"):
        with pytest.raises(ValidationError):
            adapter.validate_python(invalid)
