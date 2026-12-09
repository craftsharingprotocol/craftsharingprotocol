#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pytest>=9.0.3",
#   "jsonschema>=4.26.0",
#   "referencing>=0.37.0",
#   "pyyaml>=6.0.2",
#   "rfc3339-validator>=0.1.4",
# ]
# ///
# ruff: noqa: S101
"""Check portable corpus contracts and structural schema cases."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

CORPUS = Path(__file__).resolve().parent
SPEC = CORPUS.parent / "spec"
SUITES = sorted((CORPUS / "cases").rglob("*.json"))
SCHEMAS = sorted((SPEC / "schemas").glob("*.schema.json"))
REGISTRY = Registry().with_resources(
    (path.as_uri(), Resource.from_contents(json.loads(path.read_text()))) for path in SCHEMAS
)
CORPUS_SCHEMA = json.loads((CORPUS / "suite.schema.json").read_text())


def test_corpus_is_present() -> None:
    """Require the corpus and its case-format schema."""
    assert SUITES, "conformance cases are missing"
    assert SCHEMAS, "specification schemas are missing"
    assert "date-time" in FormatChecker.checkers, "Install the declared RFC 3339 validator for date-time checks"
    Draft202012Validator.check_schema(CORPUS_SCHEMA)


@pytest.mark.parametrize("path", SCHEMAS, ids=lambda path: path.name)
def test_schema_is_well_formed(path: Path) -> None:
    """Check each specification schema independently of the corpus examples."""
    Draft202012Validator.check_schema(json.loads(path.read_text()))


def check_rule(rule: str) -> None:
    """Resolve a corpus rule to a local specification heading or explicit anchor."""
    filename, separator, fragment = rule.partition("#")
    target = (SPEC / filename).resolve()
    assert target.is_relative_to(SPEC) and target.is_file(), rule
    if not separator:
        return
    content = target.read_text()
    anchors = set(re.findall(r'<a\s+(?:id|name)="([^"]+)"', content))
    for heading in re.findall(r"^#{1,6}\s+(.+)$", content, re.MULTILINE):
        anchor = re.sub(r"[^\w\s-]", "", heading.lower())
        anchors.add(re.sub(r"-+", "-", re.sub(r"\s+", "-", anchor.strip())))
    assert fragment in anchors, rule


@pytest.mark.parametrize("rule", ["../README.md", "missing.md", "data-model.md#missing-rule"])
def test_invalid_rule_is_rejected(rule: str) -> None:
    """Reject escaped, missing, and unknown normative references."""
    with pytest.raises(AssertionError):
        check_rule(rule)


@pytest.mark.parametrize(
    ("name", "valid", "invalid"),
    [
        ("CraftId", "craft_4z3gq4mysx9j79mr9dby5grfgq", "craft_invalid"),
        ("UserUri", "github.com/alice", "alice"),
        ("DateTime", "2026-10-27T10:00:00.000Z", "2026-10-27T10:00:00Z"),
        ("StoreUri", "csp+https://github.com/alice/work", "https://invalid?query"),
        (
            "CraftUri",
            "csp+https://github.com/alice/work#craft_4z3gq4mysx9j79mr9dby5grfgq",
            "csp+https://github.com/alice/work#other_4z3gq4mysx9j79mr9dby5grfgq",
        ),
    ],
)
def test_shared_types(name: str, valid: str, invalid: str) -> None:
    reference = (SPEC / "schemas/common.schema.json").as_uri() + f"#/$defs/{name}"
    validator = Draft202012Validator({"$ref": reference}, registry=REGISTRY, format_checker=FormatChecker())
    assert validator.is_valid(valid), name
    assert not validator.is_valid(invalid), name


def _check_bytes(value: dict) -> None:
    if set(value) == {"source"}:
        path = (CORPUS / value["source"]).resolve()
        assert path.is_relative_to(CORPUS / "fixtures")
        assert path.is_file(), f"missing fixture: {path}"
    else:
        assert set(value) == {"hex"}
        bytes.fromhex(value["hex"])


@pytest.mark.parametrize("path", SUITES, ids=lambda path: path.relative_to(CORPUS / "cases").as_posix())
def test_case_format_and_references(path: Path) -> None:
    """Require unique cases, valid rule references, and original-byte fixtures."""
    suite = json.loads(path.read_text())
    Draft202012Validator(CORPUS_SCHEMA).validate(suite)
    identifiers = [case["id"] for case in suite["tests"]]
    assert len(identifiers) == len(set(identifiers))
    for case in suite["tests"]:
        check_rule(case["rule"])
        if "bytes" in case["input"]:
            _check_bytes(case["input"]["bytes"])
        if "asset" in case["input"]:
            _check_bytes(case["input"]["asset"])
        elif suite["operation"] == "index_digest":
            _check_bytes(case["input"]["expected_serialization"])
        elif suite["operation"] == "canonical_json" and "expected_serialization" in case["input"]:
            _check_bytes(case["input"]["expected_serialization"])
        elif suite["operation"] in {"revision", "content"}:
            for entry in case["input"]["files"]:
                _check_bytes(entry["bytes"])


CASES = [
    case
    for path in SUITES
    if (suite := json.loads(path.read_text()))["operation"] == "schema"
    for case in suite["tests"]
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_portable_schema_case(case: dict) -> None:
    """Apply the portable expected validity through locally resolved schemas."""
    filename, separator, fragment = case["input"]["schema"].partition("#")
    path = (SPEC / "schemas" / filename).resolve()
    assert path in SCHEMAS
    reference = path.as_uri() + (separator + fragment if separator else "")
    validator = Draft202012Validator({"$ref": reference}, registry=REGISTRY, format_checker=FormatChecker())
    assert validator.is_valid(case["input"]["data"]) is case["valid"], case["description"]


DOCUMENT = (SPEC / "data-model.md").read_text()
EXAMPLES = list(
    re.finditer(
        r"<!-- schema-example: (?P<schema>\S+)(?P<partial> partial)? -->\n\n"
        r"```(?P<language>yaml|json)\n(?P<value>[\s\S]*?)\n```",
        DOCUMENT,
    ),
)


def test_all_structured_examples_have_schemas() -> None:
    """Require annotations so new examples cannot escape validation."""
    assert EXAMPLES
    assert len(EXAMPLES) == len(re.findall(r"^```(?:yaml|json)$", DOCUMENT, re.MULTILINE))


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda match: f"line-{DOCUMENT[: match.start()].count(chr(10)) + 1}")
def test_data_model_example(example: re.Match[str]) -> None:
    """Check whole resources and fragments without weakening nested requirements."""
    path = SPEC / "schemas" / example["schema"]
    schema = copy.deepcopy(json.loads(path.read_text()))
    schema["$id"] = path.as_uri()
    if example["partial"]:
        schema.pop("required", None)
    value = json.loads(example["value"]) if example["language"] == "json" else yaml.safe_load(example["value"])
    Draft202012Validator(
        schema,
        registry=REGISTRY,
        format_checker=FormatChecker(),
    ).validate(value)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
