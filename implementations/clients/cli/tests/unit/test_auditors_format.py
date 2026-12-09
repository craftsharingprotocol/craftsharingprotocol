"""Strict auditor registry, request, and response contracts."""

from __future__ import annotations

import json

import pytest
from csp_sdk.model.errors import InvalidDataError
from pydantic import ValidationError

from csp.formats.auditors import DEFAULT_TIMEOUT, MAX_RESPONSE_BYTES, AuditorRequest, parse_registry, parse_response

HASH = "a" * 64
REQUEST = AuditorRequest(
    schema_version=1,
    craft_path="/staging/run x/revision",
    revision=f"sha256:{HASH}",
    files={
        "CRAFT.md": {"sha256": "b" * 64, "executable": False},
        "craft_manifest.json": {"sha256": HASH, "executable": False},
        "scripts/run.sh": {"sha256": "c" * 64, "executable": True},
    },
    destinations={},
)


def _response(**overrides: object) -> bytes:
    return json.dumps({"schema_version": 1, "cleared": True, "findings": [], "message": "", **overrides}).encode()


def _finding(**overrides: object) -> dict:
    return {"file": "CRAFT.md", "severity": "warning", "category": "policy", "description": "Check", **overrides}


def test_registry_applies_the_default_timeout() -> None:
    registry = parse_registry(
        b"schema_version: 1\nauditors:\n  security:\n    command: [csp-auditor]\n    version: '1'\n"
    )
    assert registry.auditors["security"].timeout == DEFAULT_TIMEOUT


def test_registry_accepts_integer_timeouts_and_any_executable() -> None:
    registry = parse_registry(
        b"schema_version: 1\nauditors:\n  policy:\n"
        b"    command: [bash, policy.sh, '']\n    version: v3\n    timeout: 5\n"
    )
    assert registry.auditors["policy"].command == ["bash", "policy.sh", ""]
    assert registry.auditors["policy"].timeout == 5.0


@pytest.mark.parametrize(
    "document",
    [
        b"",
        b"null",
        b"[]",
        b"schema_version: 1\n",
        b"auditors: {a: {command: [x], version: '1'}}",
        b"schema_version: 1\nauditors: {}",
        b"schema_version: 2\nauditors: {a: {command: [x], version: '1'}}",
        b"schema_version: true\nauditors: {a: {command: [x], version: '1'}}",
        b"schema_version: 1.0\nauditors: {a: {command: [x], version: '1'}}",
        b"schema_version: '1'\nauditors: {a: {command: [x], version: '1'}}",
        b"schema_version: 1\nextra: 1\nauditors: {a: {command: [x], version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1'}, a: {command: [y], version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', env: []}}",
        b"schema_version: 1\nauditors: {a: {command: [x]}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: 1}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: ''}}",
        b"schema_version: 1\nauditors: {a: {command: [], version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: x, version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: [''], version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: [1], version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: [x, \"a\\0b\"], version: '1'}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: 0}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: -1}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: .inf}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: .nan}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: '5'}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: true}}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1', timeout: null}}",
        b"schema_version: 1\nauditors: {Security: {command: [x], version: '1'}}",
        b"schema_version: 1\nauditors: {1a: {command: [x], version: '1'}}",
        b"schema_version: 1\nauditors: {\"a\\n\": {command: [x], version: '1'}}",
        b"schema_version: 1\nauditors: {" + b"a" * 65 + b": {command: [x], version: '1'}}",
        b"schema_version: 1\nauditors: {a: &x {command: [x], version: '1'}, b: *x}",
        b"schema_version: 1\nauditors: {a: {command: [x], version: '1'}",
    ],
)
def test_registry_rejects_malformed_documents(document: bytes) -> None:
    with pytest.raises(InvalidDataError):
        parse_registry(document)


@pytest.mark.parametrize(
    "overrides",
    [
        {"craft_path": "relative/revision"},
        {"craft_path": ""},
        {"craft_path": "/staging/\x00"},
        {"revision": HASH},
        {"revision": f"sha256:{'A' * 64}"},
        {"files": {}},
        {"files": {"/CRAFT.md": {"sha256": HASH, "executable": False}}},
        {"files": {"../CRAFT.md": {"sha256": HASH, "executable": False}}},
        {"files": {"a/./b": {"sha256": HASH, "executable": False}}},
        {"files": {"a//b": {"sha256": HASH, "executable": False}}},
        {"files": {"a\\b": {"sha256": HASH, "executable": False}}},
        {"files": {"CRAFT.md": {"sha256": HASH}}},
        {"files": {"CRAFT.md": {"sha256": HASH, "executable": 0}}},
        {"schema_version": 2},
        {"extra": True},
    ],
)
def test_request_rejects_invalid_fields(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        AuditorRequest.model_validate({**REQUEST.model_dump(), **overrides})


@pytest.mark.parametrize(
    "raw",
    [
        _response(),
        _response(findings=[_finding()], message="Review the warning.") + b"\n \t\n",
        _response(cleared=False, message="Blocked the whole craft."),
        _response(findings=[_finding(severity="critical", file="scripts/run.sh")]),
    ],
)
def test_response_accepts_completed_assessments(raw: bytes) -> None:
    response = parse_response(raw, REQUEST)
    assert response.model_dump(mode="json") == json.loads(raw)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"null",
        b"[]",
        _response() + _response(),
        _response() + b"done",
        b"\xef\xbb\xbf" + _response(),
        b'{"schema_version":1,"cleared":true,"findings":[],"message":"\xff"}',
        b'{"schema_version":1,"schema_version":1,"cleared":true,"findings":[],"message":""}',
        b'{"schema_version":1,"cleared":true,"findings":[],"message":"","score":NaN}',
        _response(schema_version=2),
        _response(schema_version=True),
        _response(schema_version=1.0),
        _response(cleared="true"),
        _response(cleared=1),
        _response(message=None),
        _response(auditor="security"),
        b'{"schema_version":1,"cleared":true,"findings":[]}',
        _response(findings=[_finding(severity="info")]),
        _response(findings=[_finding(category="")]),
        _response(findings=[_finding(description="")]),
        _response(findings=[_finding(line=3)]),
        _response(findings=[{k: v for k, v in _finding().items() if k != "file"}]),
        _response(findings=[_finding(file="missing.md")]),
        _response(findings=[_finding(file="/staging/run x/revision/CRAFT.md")]),
        _response(findings=[_finding(file="../CRAFT.md")]),
        _response(findings=[_finding(file="scripts\\run.sh")]),
        _response(findings=[_finding(file="scripts//run.sh")]),
        _response(message="x" * MAX_RESPONSE_BYTES),
    ],
)
def test_response_rejects_anything_but_one_valid_document(raw: bytes) -> None:
    with pytest.raises(InvalidDataError):
        parse_response(raw, REQUEST)
