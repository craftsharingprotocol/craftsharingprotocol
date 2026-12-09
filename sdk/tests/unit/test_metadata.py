"""Metadata constraints, immutable document views, and revision history."""

from copy import deepcopy
from json import loads
from pathlib import Path
from typing import Never

import pytest
import yaml
from helpers import OTHER_ID, STAMP, build_revision, valid_metadata
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from csp_sdk.model import check_history, check_kinds, metadata, parse_metadata
from csp_sdk.model._metadata import Metadata, Schema
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import RevisionFiles, verify_revision
from csp_sdk.model.schemas import document_schema

SCHEMA_CASES = loads(
    (Path(__file__).resolve().parents[3] / "specification/conformance/cases/data-model/schema.json").read_text()
)["tests"]

RELATED_CRAFT_CASES = [
    case for case in SCHEMA_CASES if case["input"]["schema"] == "craft_metadata.schema.json#/$defs/RelatedCraft"
]
assert RELATED_CRAFT_CASES, "Related Craft conformance cases are missing"

EVIDENCE_CASES = [case for case in SCHEMA_CASES if case["input"]["schema"] == "evidence.schema.json"]
assert EVIDENCE_CASES, "Evidence conformance cases are missing"

CLIENT_ENVIRONMENT_CASES = [case for case in SCHEMA_CASES if case["id"].startswith("environment-client-")]
assert CLIENT_ENVIRONMENT_CASES, "Client name conformance cases are missing"


@pytest.mark.parametrize("case", CLIENT_ENVIRONMENT_CASES, ids=[case["id"] for case in CLIENT_ENVIRONMENT_CASES])
@pytest.mark.parametrize("field", ["provenance", "evidence"])
def test_observed_client_name_contract(case: dict, field: str) -> None:
    """Preserve observed names and reject invalid names at both metadata boundaries."""
    data = valid_metadata()
    if field == "evidence":
        data[field] = [{"summary": "Observed"}]
    data[field][0]["environment"] = deepcopy(case["input"]["data"])
    portable = loads(
        (Path(__file__).resolve().parents[3] / "specification/spec/schemas/evidence.schema.json").read_text()
    )
    validator = Draft202012Validator({"$ref": "#/$defs/Environment", "$defs": portable["$defs"]})
    assert validator.is_valid(case["input"]["data"]) == case["valid"]
    assert Draft202012Validator(document_schema("craft_metadata")).is_valid(data) == case["valid"]
    if case["valid"]:
        parsed = parse_metadata(yaml.safe_dump(data, allow_unicode=True).encode())
        assert parsed.document()[field][0]["environment"] == case["input"]["data"]
    else:
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())


@pytest.mark.parametrize("case", EVIDENCE_CASES, ids=[case["id"] for case in EVIDENCE_CASES])
def test_evidence_contract(case: dict) -> None:
    """Apply portable source-addressing cases to parsing and the SDK's advertised schema."""
    data = valid_metadata()
    data["evidence"] = deepcopy(case["input"]["data"])
    assert Draft202012Validator(document_schema("craft_metadata")).is_valid(data) == case["valid"]
    if case["valid"]:
        assert parse_metadata(yaml.safe_dump(data).encode()).document()["evidence"] == data["evidence"]
    else:
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())


@pytest.mark.parametrize("case", RELATED_CRAFT_CASES, ids=[case["id"] for case in RELATED_CRAFT_CASES])
def test_related_craft_contract(case: dict) -> None:
    """Apply portable relationship cases to runtime parsing and advertised schemas."""
    data = valid_metadata()
    data["related_crafts"] = [deepcopy(case["input"]["data"])]
    assert Draft202012Validator(document_schema("craft_metadata")).is_valid(data) == case["valid"]
    if case["valid"]:
        assert parse_metadata(yaml.safe_dump(data).encode()).document()["related_crafts"] == data["related_crafts"]
    else:
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())


def test_environment_keeps_agent_host_separate_from_logical_agent() -> None:
    """Preserve independently observed application and profile identities."""
    data = valid_metadata()
    observed = {
        **data["provenance"][0]["environment"],
        "csp.agent_host.name": "claude-code",
        "csp.agent_host.version": "2.1.270",
        "gen_ai.agent.name": "csp:extract-agent",
        "gen_ai.agent.version": "2026-11-08",
    }
    data["provenance"][0]["environment"] = observed
    result = parse_metadata(yaml.safe_dump(data).encode())
    assert result.document()["provenance"][0]["environment"] == observed


@pytest.mark.parametrize("key", ["csp.agent_host.name", "csp.agent_host.version"])
@pytest.mark.parametrize("value", [123, True, ["claude-code"]])
def test_agent_host_types_agree_in_portable_schema_and_sdk(key: str, value: object) -> None:
    """Enforce string values at both portable metadata boundaries."""
    schema = loads(
        (Path(__file__).resolve().parents[3] / "specification/spec/schemas/evidence.schema.json").read_text()
    )
    validator = Draft202012Validator({"$ref": "#/$defs/Environment", "$defs": schema["$defs"]})
    assert validator.is_valid({key: "observed"})
    assert not validator.is_valid({key: value})
    data = valid_metadata()
    data["provenance"][0]["environment"][key] = value
    with pytest.raises(InvalidDataError):
        parse_metadata(yaml.safe_dump(data).encode())


@pytest.mark.parametrize(
    "field", ["tags", "preferences", "effort", "evidence", "funding", "related_crafts", "extensions"]
)
def test_optional_metadata_null_schema_matches_runtime(field: str) -> None:
    """Optional metadata is omitted, while explicit null remains invalid in direct model schemas."""
    document = valid_metadata()
    schema = Draft202012Validator(Metadata.model_json_schema(by_alias=True))
    assert schema.is_valid(document)
    document[field] = None
    assert not schema.is_valid(document)
    with pytest.raises(ValidationError):
        Metadata.model_validate(document)


def test_nested_optional_metadata_null_schema_matches_runtime() -> None:
    """Referenced metadata models retain the same omission rule."""
    document = valid_metadata()
    document["evidence"] = [{"summary": "Observed", "at": None}]
    assert not Draft202012Validator(Metadata.model_json_schema(by_alias=True)).is_valid(document)
    with pytest.raises(ValidationError):
        Metadata.model_validate(document)


def test_freeform_metadata_null_values_are_preserved() -> None:
    """Schema normalization does not impose omission rules inside arbitrary JSON metadata."""

    class Freeform(Schema):
        value: dict

    document = {"value": {"tags": None, "nested": {"anyOf": [{"type": "null"}], "default": None}}}
    original = deepcopy(document)
    assert Draft202012Validator(Freeform.model_json_schema()).is_valid(document)
    assert Freeform.model_validate(document).value == original["value"]
    assert document == original


class TestMetadataAcceptance:
    """Valid metadata boundaries and detached document views."""

    def test_zero_effort_and_zero_length_window(self) -> None:
        """Preserve measured zero values and inclusive measurement windows."""
        data = valid_metadata()
        data["effort"] = {
            "model_cost_usd": 0,
            "agent_duration_minutes": 0,
            "human_turn_count": 0,
            "model_usage": [
                {
                    "model": {"name": "example"},
                    "input_tokens": 10,
                    "cache_read_tokens": 10,
                    "cache_write_tokens": 0,
                    "model_response_count": 0,
                },
                {
                    "model": {"name": "cache-writes"},
                    "input_tokens": 1000,
                    "cache_read_tokens": 800,
                    "cache_write_tokens": 100,
                },
                {"model": {"name": "partial"}, "cache_read_tokens": 10},
            ],
            "sources": [{"reference": "file:///session", "window_start": STAMP, "window_end": STAMP}],
        }
        assert parse_metadata(yaml.safe_dump(data).encode()).document()["effort"] == data["effort"]

    @pytest.mark.parametrize("description", [pytest.param("é", id="minimum"), pytest.param("é" * 1024, id="maximum")])
    def test_description_at_character_limits(self, description: str) -> None:
        """Count multibyte description text by characters at both boundaries."""
        data = valid_metadata()
        data["description"] = description

        result = parse_metadata(yaml.safe_dump(data).encode())

        assert result.description == description

    @pytest.mark.parametrize(
        "value", [pytest.param("a", id="minimum"), pytest.param("é" * 4096, id="maximum-utf8-bytes")]
    )
    def test_extension_at_byte_limits(self, value: str) -> None:
        """Accept extension values at both UTF-8 byte boundaries."""
        data = valid_metadata()
        data["extensions"] = {"example.com/opaque": {"value": value, "allowed_audience": {"scope": "public"}}}

        result = parse_metadata(yaml.safe_dump(data, allow_unicode=True).encode())

        assert result.document()["extensions"] == data["extensions"]

    def test_metadata_at_byte_limit(self) -> None:
        """Accept frontmatter at its inclusive byte limit and retain only its fields."""
        data = valid_metadata()
        raw = yaml.safe_dump(data).encode().ljust(65536, b" ")

        result = parse_metadata(raw)

        assert result.raw == dump(data)
        assert result.document() == data

    def test_unknown_extensions_are_preserved(self) -> None:
        """Preserve namespaced extension values without interpreting their content."""
        data = valid_metadata()
        data["extensions"] = {
            "example.com/opaque": {"value": "do not interpret", "allowed_audience": {"scope": "public"}}
        }
        assert parse_metadata(yaml.safe_dump(data).encode()).document() == data

    def test_document_edits_do_not_mutate_metadata(self) -> None:
        """Keep returned document mutations isolated from the immutable metadata view."""
        result = parse_metadata(yaml.safe_dump(valid_metadata()).encode())
        changed = result.document()
        changed["name"] = "tampered"
        assert result.name == "retry-helper"
        assert result.document()["name"] == "retry-helper"


class TestMetadataRejection:
    """Invalid metadata bounds, field values, and provenance."""

    @pytest.mark.parametrize("value", [-1, True, 1.5, "1"])
    @pytest.mark.parametrize(
        "field",
        [
            "human_turn_count",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "tool_call_count",
            "model_response_count",
        ],
    )
    def test_effort_counters(self, field: str, value: object) -> None:
        """Reject counters that are not nonnegative integers."""
        data = valid_metadata()
        data["effort"] = (
            {field: value}
            if field == "human_turn_count"
            else {"model_usage": [{"model": {"name": "example"}, field: value}]}
        )
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())

    @pytest.mark.parametrize("value", [-0.1, float("inf"), float("nan"), True, "1"])
    @pytest.mark.parametrize("field", ["model_cost_usd", "agent_duration_minutes"])
    def test_effort_amounts(self, field: str, value: object) -> None:
        """Reject negative, nonfinite, and coercible measurement values."""
        data = valid_metadata()
        data["effort"] = {field: value}
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())

    @pytest.mark.parametrize(
        "source",
        [
            {},
            {"window_start": STAMP},
            {
                "reference": "file:///session",
                "window_start": "2026-01-16T00:00:00.000Z",
                "window_end": "2026-01-15T00:00:00.000Z",
            },
        ],
    )
    def test_effort_sources(self, source: dict) -> None:
        """Require a session reference and ordered measurement bounds."""
        data = valid_metadata()
        data["effort"] = {"sources": [source]}
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())

    @pytest.mark.parametrize(
        "description", [pytest.param("", id="empty"), pytest.param("é" * 1025, id="one-character-over-maximum")]
    )
    def test_description_outside_character_limits(self, description: str) -> None:
        """Reject empty descriptions and those exceeding the character limit."""
        data = valid_metadata()
        data["description"] = description

        with pytest.raises(InvalidDataError) as error:
            parse_metadata(yaml.safe_dump(data).encode())
        assert error.value.path == CRAFT_DOCUMENT_FILENAME

    @pytest.mark.parametrize(
        "value", [pytest.param("", id="empty"), pytest.param("é" * 4096 + "a", id="one-utf8-byte-over-maximum")]
    )
    def test_extension_outside_byte_limits(self, value: str) -> None:
        """Reject extension values outside the UTF-8 byte boundaries."""
        data = valid_metadata()
        data["extensions"] = {"example.com/opaque": {"value": value, "allowed_audience": {"scope": "public"}}}

        with pytest.raises(InvalidDataError) as error:
            parse_metadata(yaml.safe_dump(data, allow_unicode=True).encode())
        assert error.value.path == CRAFT_DOCUMENT_FILENAME

    def test_metadata_one_byte_over_limit(self) -> None:
        """Reject metadata immediately beyond the document byte limit."""
        raw = yaml.safe_dump(valid_metadata()).encode().ljust(65537, b" ")

        with pytest.raises(InvalidDataError) as error:
            parse_metadata(raw)
        assert error.value.path == CRAFT_DOCUMENT_FILENAME

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("csp_spec", "0.2.0"),
            ("description", "a\nb"),
            ("description", "a\u2028b"),
            ("kinds", []),
            ("kinds", ["procedure", "procedure"]),
            ("kinds", ["intention", "note"]),
            ("applicability_contexts", []),
            ("tags", None),
            ("effort", {"human_turn_count": True}),
            ("preferences", [{"key": "x", "acquire": "[Run this](https://example.com)"}]),
        ],
    )
    def test_metadata_constraints(self, key: str, value: object) -> None:
        """Enforce field types, required content, supported versions, and metadata semantics."""
        data = valid_metadata()
        data[key] = value
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())

    def test_unknown_top_level_fields_are_kept_out_of_the_known_view(self) -> None:
        """Accept unknown top-level keys, keep them in the document, and omit them from the known view."""
        data = {**valid_metadata(), "format": "markdown", "version": None, "x-team": {"owner": "ops"}}
        metadata = parse_metadata(yaml.safe_dump(data, sort_keys=False).encode())
        assert metadata.unknown_fields == ("format", "version", "x-team")
        assert metadata.document() == data
        assert metadata.known_document() == valid_metadata()

    def test_unknown_nested_fields_are_still_rejected(self) -> None:
        """Only top-level keys are open; nested mappings keep their closed shapes."""
        data = valid_metadata()
        data["provenance"][0]["unexpected"] = True
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"action": "revised", "parent": "sha256:" + "a" * 64}, id="history-must-start-with-creation"),
            pytest.param({"at": "2025-02-29T13:07:00.000Z"}, id="invalid-calendar-date"),
            pytest.param({"at": "2026-09-21T13:07:00.000+00:00"}, id="noncanonical-offset"),
        ],
    )
    def test_provenance_constraints(self, changes: dict[str, object]) -> None:
        """Require creation first and canonical timestamps with valid calendar dates."""
        data = valid_metadata()
        data["provenance"][0].update(changes)
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(data).encode())

    def test_metadata_rejects_unquoted_timestamp(self) -> None:
        """Reject YAML timestamp objects where the wire format requires a string."""
        raw = yaml.safe_dump(valid_metadata()).replace("'" + STAMP + "'", STAMP).encode()
        with pytest.raises(InvalidDataError):
            parse_metadata(raw)

    def test_malformed_yaml_preserves_parser_diagnostics(self) -> None:
        """Keep document location, code, and the original YAML parser cause."""
        raw = yaml.safe_dump(valid_metadata()).encode().replace(b"description: Bound retries", b"description: [")

        with pytest.raises(InvalidDataError) as error:
            parse_metadata(raw)
        assert error.value.path == CRAFT_DOCUMENT_FILENAME
        assert error.value.code == "invalid_document"
        assert isinstance(error.value.__cause__, yaml.YAMLError)
        assert error.value.detail == str(error.value.__cause__)

    def test_schema_failure_preserves_validation_cause(self) -> None:
        """Chain missing required metadata fields under the default data code."""
        data = valid_metadata()
        del data["description"]

        with pytest.raises(InvalidDataError) as error:
            parse_metadata(yaml.safe_dump(data).encode())
        assert error.value.code == "invalid_data"
        assert error.value.path == CRAFT_DOCUMENT_FILENAME
        assert isinstance(error.value.__cause__, ValidationError)

    def test_schema_boundary_propagates_programming_value_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep unexpected schema implementation errors distinct from invalid input."""
        raw = yaml.safe_dump(valid_metadata()).encode()

        def fail(*_args: object, **_kwargs: object) -> Never:
            raise ValueError("schema implementation bug")

        monkeypatch.setattr(metadata.Metadata, "model_validate", fail)

        with pytest.raises(ValueError, match="schema implementation bug") as error:
            parse_metadata(raw)
        assert not isinstance(error.value, InvalidDataError)


class TestHistoryAcceptance:
    """Append-only provenance with evidence selected for each revision."""

    def test_history_accepts_appended_revision(self, revision: tuple[RevisionFiles, str]) -> None:
        """Accept history extended by a revision pointing to the verified parent digest."""
        parent = verify_revision(*revision)
        data = valid_metadata()
        data["provenance"].append({**deepcopy(data["provenance"][0]), "action": "revised", "parent": parent.digest})
        child = verify_revision(*build_revision(data))
        check_history(parent.metadata, child.metadata, parent.digest)

    @pytest.mark.parametrize(
        "summaries",
        [
            pytest.param(["Third", "First"], id="reordered-retained-evidence"),
            pytest.param(["New", "First", "Third"], id="prepended-new-evidence"),
        ],
    )
    def test_history_accepts_selected_evidence(self, summaries: list[str]) -> None:
        """Accept evidence selected and ordered for the new revision."""
        data = valid_metadata()
        data["evidence"] = [{"summary": summary} for summary in ["First", "Second", "Third"]]
        parent = verify_revision(*build_revision(data))
        data["provenance"].append({**deepcopy(data["provenance"][0]), "action": "revised", "parent": parent.digest})
        data["evidence"] = [{"summary": summary} for summary in summaries]
        child = parse_metadata(yaml.safe_dump(data).encode())
        check_history(parent.metadata, child, parent.digest)


class TestHistoryRejection:
    """Revision history that breaks identity or ancestry."""

    def test_history_rejects_unchanged_revision(self, revision: tuple[RevisionFiles, str]) -> None:
        """Require a child to append provenance rather than repeat its parent history."""
        parent = verify_revision(*revision)
        with pytest.raises(InvalidDataError) as error:
            check_history(parent.metadata, parent.metadata, parent.digest)
        assert error.value.path == "provenance"

    @pytest.mark.parametrize(
        ("changes", "path"),
        [
            pytest.param({"id": OTHER_ID}, "provenance", id="changed-craft-id"),
            pytest.param({"kinds": ["intention"]}, "kinds", id="procedure-changed-to-intention"),
        ],
    )
    def test_history_preserves_craft_identity(
        self, revision: tuple[RevisionFiles, str], changes: dict[str, object], path: str
    ) -> None:
        """Reject revisions that change the craft identity or its immutable kind."""
        parent = verify_revision(*revision)
        data = parent.metadata.document()
        data["provenance"].append({**deepcopy(data["provenance"][0]), "action": "revised", "parent": parent.digest})
        data.update(changes)
        child = parse_metadata(yaml.safe_dump(data).encode())
        with pytest.raises(InvalidDataError) as error:
            check_history(parent.metadata, child, parent.digest)
        assert error.value.path == path

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param(["procedure"], ["intention"], id="procedure-changed-to-intention"),
            pytest.param(["intention"], ["procedure"], id="intention-changed-to-procedure"),
        ],
    )
    def test_kinds_reject_changing_between_an_intention_and_its_answer(
        self, before: list[str], after: list[str]
    ) -> None:
        """Require one ID to stay an intention or stay a non-intention, without needing history."""
        data = valid_metadata()
        data["kinds"] = before
        parent = parse_metadata(yaml.safe_dump(data).encode())
        data["kinds"] = after
        child = parse_metadata(yaml.safe_dump(data).encode())
        with pytest.raises(InvalidDataError) as error:
            check_kinds(parent, child)
        assert error.value.path == "kinds"

    def test_kinds_accept_other_changes_of_kind(self) -> None:
        """Allow adding a kind that is not an intention."""
        data = valid_metadata()
        data["kinds"] = ["procedure"]
        parent = parse_metadata(yaml.safe_dump(data).encode())
        data["kinds"] = ["procedure", "note"]
        check_kinds(parent, parse_metadata(yaml.safe_dump(data).encode()))

    def test_history_rejects_rewritten_provenance(self, revision: tuple[RevisionFiles, str]) -> None:
        """Require existing provenance records to remain unchanged."""
        parent = verify_revision(*revision)
        data = parent.metadata.document()
        data["provenance"][0]["by"] = "github.com/someone-else"
        data["provenance"].append({**deepcopy(data["provenance"][0]), "action": "revised", "parent": parent.digest})
        child = parse_metadata(yaml.safe_dump(data).encode())
        with pytest.raises(InvalidDataError) as error:
            check_history(parent.metadata, child, parent.digest)
        assert error.value.path == "provenance"

    def test_history_rejects_wrong_parent_digest(self, revision: tuple[RevisionFiles, str]) -> None:
        """Require appended provenance to name the verified parent digest."""
        parent = verify_revision(*revision)
        data = parent.metadata.document()
        data["provenance"].append(
            {**deepcopy(data["provenance"][0]), "action": "revised", "parent": "sha256:" + "a" * 64}
        )
        child = parse_metadata(yaml.safe_dump(data).encode())
        with pytest.raises(InvalidDataError) as error:
            check_history(parent.metadata, child, parent.digest)
        assert error.value.path == "provenance"


def test_model_identity_preserves_observed_fields() -> None:
    """Retain exact recorded model names without inference."""
    identity = {"name": "same-name"}
    data = valid_metadata()
    data["effort"] = {"model": identity, "model_usage": [{"model": dict(identity), "input_tokens": 10}]}
    assert parse_metadata(yaml.safe_dump(data).encode()).document()["effort"] == data["effort"]


@pytest.mark.parametrize("field", ["model", "model_usage"])
@pytest.mark.parametrize(
    "identity",
    [
        "same-name",
        {},
        {"name": " "},
        {"name": "same-name", "provider": "provider-a"},
        {"name": "same-name", "extra": True},
    ],
)
def test_model_identity_rejects_invalid_wire_shapes(field: str, identity: object) -> None:
    """Reject scalar model names, empty identities, and unsupported fields."""
    data = valid_metadata()
    data["effort"] = {field: identity if field == "model" else [{"model": identity}]}
    with pytest.raises(InvalidDataError):
        parse_metadata(yaml.safe_dump(data).encode())
