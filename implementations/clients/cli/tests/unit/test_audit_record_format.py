"""Strict audit record contract."""

from __future__ import annotations

import pytest
import yaml
from csp_sdk.model.errors import InvalidDataError

from csp.formats.auditors import AuditorRequest, PipelineAuditRecord, parse_audit_record
from csp.workflow.auditors import PipelineVerdict

FILES = {
    "CRAFT.md": {"sha256": "b" * 64, "executable": False},
    "craft_manifest.json": {"sha256": "a" * 64, "executable": False},
}


def _result(auditor: str = "security", *, cleared: bool = True, severity: str = "warning", file: str = "") -> dict:
    findings = [{"file": file, "severity": severity, "category": "c", "description": "d"}] if file else []
    return {"auditor": auditor, "version": "1", "cleared": cleared, "findings": findings, "message": ""}


def _record(**overrides: object) -> dict:
    return {"schema_version": 1, "audited_files": FILES, "auditors": [_result()], "destinations": {}, **overrides}


def _parse(document: dict) -> PipelineAuditRecord:
    return parse_audit_record(yaml.safe_dump(document).encode(), "record.yaml")


def test_a_complete_record_round_trips() -> None:
    record = _parse(_record(auditors=[_result("company", file="CRAFT.md"), _result("security")]))
    assert record.cleared
    assert _parse(record.model_dump(mode="json", by_alias=True)) == record


@pytest.mark.parametrize(
    ("auditors", "cleared"),
    [
        ([_result("a"), _result("b")], True),
        ([_result("a"), _result("b", cleared=False)], False),
        ([_result("a", severity="critical", file="CRAFT.md")], False),
        ([_result("a", severity="warning", file="CRAFT.md")], True),
    ],
)
def test_clearance_is_derived_from_every_auditor(auditors: list[dict], cleared: bool) -> None:
    assert _parse(_record(auditors=auditors)).cleared is cleared


@pytest.mark.parametrize(
    "document",
    [
        _record(auditors=[]),
        _record(audited_files={}),
        _record(auditors=[_result("b"), _result("a")]),
        _record(auditors=[_result("a"), _result("a")]),
        _record(auditors=[_result(file="scripts/other.sh")]),
        _record(policy="sha256:" + "d" * 64),
        _record(schema_version=True),
        _record(schema_version=2),
        _record(cleared=True),
        {"cleared": True, "findings": [], "message": "", "audited_files": FILES},
    ],
    ids=[
        "no-auditors",
        "no-files",
        "unsorted",
        "duplicate",
        "unaudited-file",
        "stored-policy",
        "bool-version",
        "future-version",
        "stored-clearance",
        "legacy-verdict",
    ],
)
def test_rejects_an_invalid_record(document: dict) -> None:
    with pytest.raises(InvalidDataError):
        _parse(document)


def test_rejects_duplicate_keys() -> None:
    raw = yaml.safe_dump(_record()).encode() + b"schema_version: 1\n"
    with pytest.raises(InvalidDataError):
        parse_audit_record(raw, "record.yaml")


def test_a_pipeline_verdict_binds_the_request_files() -> None:
    request = AuditorRequest(
        schema_version=1, craft_path="/staging/revision", revision="sha256:" + "a" * 64, files=FILES, destinations={}
    )
    results = _parse(_record(auditors=[_result("a"), _result("b", cleared=False)])).auditors
    record = PipelineVerdict(tuple(results)).record(request)
    assert record.audited_files == request.files
    assert [result.auditor for result in record.auditors] == ["a", "b"]
    assert not record.cleared
