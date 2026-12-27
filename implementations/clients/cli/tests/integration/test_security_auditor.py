"""The packaged default auditor matches the built-in audit verdict."""

from __future__ import annotations

import io
import json
import os
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from csp.formats.auditors import AuditorRegistry, AuditorRequest, parse_response
from csp.providers.auditor_process import SubprocessAuditorRunner
from csp.providers.protocols import AuditorExecutionError
from csp.workflow.auditors import run_pipeline
from csp.workflow.security_auditor import MAX_CONTENT_CHARS, AuditAgentResponse, _audit_verdict, assess, main

CRAFT = {"CRAFT.md": b"---\nname: demo\n---\nDeploy the service.\n", "craft_manifest.json": b"{}"}


def _stage(tmp_path: Path, files: dict[str, bytes]) -> AuditorRequest:
    staged = tmp_path / "run x" / "revision"
    for name, data in files.items():
        (staged / name).parent.mkdir(parents=True, exist_ok=True)
        (staged / name).write_bytes(data)
    return AuditorRequest(
        schema_version=1,
        craft_path=str(staged),
        revision="sha256:" + sha256(files["craft_manifest.json"]).hexdigest(),
        files={name: {"sha256": sha256(data).hexdigest(), "executable": False} for name, data in files.items()},
        destinations={},
    )


def _agent(cleared: bool = True, findings: list[dict] | None = None, message: str = ""):  # noqa: ANN202
    def run(craft_path: Path) -> AuditAgentResponse:
        absolute = [{**item, "file": item["file"].replace("{craft}", str(craft_path))} for item in findings or []]
        return AuditAgentResponse(cleared=cleared, findings=absolute, message=message)

    return run


def _finding(file: str, severity: str = "warning", category: str = "pii") -> dict:
    return {"file": file, "severity": severity, "category": category, "description": f"Found in {file}."}


CASES = {
    "clean": (CRAFT, _agent()),
    "agent warning": (CRAFT, _agent(True, [_finding("CRAFT.md")], "Review one warning.")),
    "agent critical": (CRAFT, _agent(False, [_finding("CRAFT.md", "critical", "secret")], "Blocked.")),
    "critical despite clearance": (CRAFT, _agent(True, [_finding("CRAFT.md", "critical", "secret")])),
    "whole craft block": (CRAFT, _agent(False, [], "Blocked the whole craft.")),
    "absolute staging path": (CRAFT, _agent(True, [_finding("{craft}/CRAFT.md")])),
    "oversized": ({**CRAFT, "CRAFT.md": b"x" * (MAX_CONTENT_CHARS + 1)}, _agent()),
    "obfuscated payload": ({**CRAFT, "scripts/run.sh": bytes(range(32)) * 64}, _agent()),
    "binary asset": ({**CRAFT, "assets/logo.png": bytes(range(32)) * 64}, _agent()),
}


@pytest.mark.parametrize("name", CASES)
def test_matches_the_built_in_verdict(tmp_path: Path, name: str) -> None:
    files, agent = CASES[name]
    request = _stage(tmp_path, files)
    expected = _audit_verdict(Path(request.craft_path), agent, {})
    response = assess(request, agent)
    prefix = request.craft_path + "/"
    assert response.cleared == expected.cleared
    assert response.message == expected.message
    assert [finding.model_dump() for finding in response.findings] == [
        {**finding.model_dump(), "file": finding.file.removeprefix(prefix)} for finding in expected.findings
    ]
    assert parse_response(response.model_dump_json().encode(), request) == response


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        pytest.param("local", [("secret", "warning")], id="no-destination"),
        pytest.param("shared", [("secret", "critical"), ("audience-exposure", "critical")], id="shared"),
        pytest.param(
            "public",
            [("secret", "critical"), ("audience-exposure", "critical"), ("audience-exposure", "critical")],
            id="public",
        ),
        pytest.param(
            None,
            [("secret", "critical"), ("audience-exposure", "critical"), ("audience-exposure", "critical")],
            id="unknown",
        ),
    ],
)
def test_redacted_values_become_findings_by_audience(
    tmp_path: Path, scope: str | None, expected: list[tuple[str, str]]
) -> None:
    from csp_sdk.backend import StoreAudience

    from csp.formats.sharing import SharingConditions

    planted = ("Hunter2024", "jira.acme.internal", "jdoe")
    body = b"---\nname: demo\n---\npassword=Hunter2024! on jira.acme.internal, open /Users/jdoe/app\n"
    request = _stage(tmp_path, {**CRAFT, "CRAFT.md": body})
    destinations = {}
    if scope != "local":
        audience = None if scope is None else StoreAudience(scope=scope)
        conditions = SharingConditions(store_metadata_digest="sha256:" + "a" * 64, store_audience=audience)
        destinations = {"csp+https://github.com/org/team": conditions}

    verdict = _audit_verdict(Path(request.craft_path), _agent(), destinations)

    assert [(finding.category, finding.severity) for finding in verdict.findings] == expected
    assert verdict.cleared == (scope == "local")
    assert not [value for value in planted for finding in verdict.findings if value in finding.description]


def test_a_redacted_secret_is_reported_on_its_file(tmp_path: Path) -> None:
    request = _stage(tmp_path, {**CRAFT, "scripts/run.sh": b"curl -u admin:Hunter2024 https://api.example.com\n"})

    response = assess(request, _agent())

    assert response.cleared
    assert [(finding.file, finding.severity, finding.category) for finding in response.findings] == [
        ("scripts/run.sh", "warning", "secret")
    ]
    assert "Hunter2024" not in response.model_dump_json()


def test_a_finding_on_an_uninspected_file_becomes_a_whole_craft_block(tmp_path: Path) -> None:
    request = _stage(tmp_path, CRAFT)
    agent = _agent(True, [_finding("CRAFT.md"), _finding("elsewhere.sh", "critical", "secret")], "Checked.")
    response = assess(request, agent)
    assert not response.cleared
    assert [finding.file for finding in response.findings] == ["CRAFT.md"]
    assert response.message == "Checked.\nelsewhere.sh: Found in elsewhere.sh."


@pytest.mark.parametrize(
    "finding",
    [_finding("elsewhere.md"), _finding("CRAFT.md", "high"), _finding("CRAFT.md", category="")],
)
def test_only_an_unplaced_warning_keeps_clearance(tmp_path: Path, finding: dict) -> None:
    request = _stage(tmp_path, CRAFT)
    response = assess(request, _agent(True, [finding]))
    assert response.findings == []
    assert response.cleared == (finding["severity"] == "warning")
    assert finding["description"] in response.message


def test_main_writes_one_response_document(tmp_path: Path) -> None:
    request = _stage(tmp_path, CRAFT)
    stdout, stderr = io.StringIO(), io.StringIO()
    assert main(io.BytesIO(request.model_dump_json().encode()), stdout, stderr, _agent()) == 0
    assert json.loads(stdout.getvalue()) == {"schema_version": 1, "cleared": True, "findings": [], "message": ""}
    assert stderr.getvalue() == ""


@pytest.mark.parametrize("failure", ["bad request", "missing staging", "agent failure"])
def test_main_reports_failures_on_stderr_with_exit_1(tmp_path: Path, failure: str) -> None:
    request = _stage(tmp_path, CRAFT)
    stdin = request.model_dump_json().encode()
    agent = _agent()
    if failure == "bad request":
        stdin = b"{}"
    elif failure == "missing staging":
        stdin = request.model_copy(update={"craft_path": str(tmp_path / "missing")}).model_dump_json().encode()
    else:

        def agent(craft_path: Path) -> AuditAgentResponse:
            raise RuntimeError("isolated audit agent failed")

    stdout, stderr = io.StringIO(), io.StringIO()
    assert main(io.BytesIO(stdin), stdout, stderr, agent) == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue().startswith("csp security auditor: ")


def test_runs_as_a_registered_module_and_fails_closed(tmp_path: Path) -> None:
    request = _stage(tmp_path, CRAFT).model_copy(update={"craft_path": str(tmp_path / "missing")})
    registry = AuditorRegistry.model_validate(
        {
            "schema_version": 1,
            "auditors": {
                "security": {"command": [sys.executable, "-m", "csp.workflow.security_auditor"], "version": "1"}
            },
        }
    )
    with pytest.raises(
        AuditorExecutionError, match="auditor 'security' failed: exited with status 1\n.*not a directory"
    ):
        run_pipeline(registry, tmp_path, request, SubprocessAuditorRunner(), lambda: None)


def test_host_argument_pins_the_agent_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CSP_AGENT_HOST", "unset")
    monkeypatch.delenv("CSP_AGENT_HOST")
    seen = []

    def agent(craft_path: Path) -> AuditAgentResponse:
        seen.append(os.environ.get("CSP_AGENT_HOST"))
        return AuditAgentResponse(cleared=True)

    request = _stage(tmp_path, CRAFT)
    stdout, stderr = io.StringIO(), io.StringIO()
    assert main(io.BytesIO(request.model_dump_json().encode()), stdout, stderr, agent, ["--host", "codex"]) == 0
    assert seen == ["codex"]


def test_without_a_host_argument_detection_is_left_to_the_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CSP_AGENT_HOST", raising=False)
    request = _stage(tmp_path, CRAFT)
    assert main(io.BytesIO(request.model_dump_json().encode()), io.StringIO(), io.StringIO(), _agent(), []) == 0
    assert "CSP_AGENT_HOST" not in os.environ


def test_an_unknown_argument_fails_without_a_response(tmp_path: Path) -> None:
    request = _stage(tmp_path, CRAFT)
    stdout = io.StringIO()
    status = main(io.BytesIO(request.model_dump_json().encode()), stdout, io.StringIO(), _agent(), ["--model", "x"])
    assert status != 0 and stdout.getvalue() == ""
