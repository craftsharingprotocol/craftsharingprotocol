"""Running the configured auditor pipeline and aggregating results."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.formats.auditors import AuditorRegistry, AuditorRequest
from csp.providers.auditor_process import SubprocessAuditorRunner
from csp.providers.protocols import AuditorExecutionError, AuditorRunner
from csp.workflow.auditors import run_pipeline

HASH = "a" * 64
REQUEST = AuditorRequest(
    schema_version=1,
    craft_path="/staging/run x/revision",
    revision=f"sha256:{HASH}",
    files={
        "CRAFT.md": {"sha256": "b" * 64, "executable": False},
        "craft_manifest.json": {"sha256": HASH, "executable": False},
    },
    destinations={},
)


def _response(cleared: bool = True, *findings: tuple[str, str], message: str = "") -> bytes:
    return json.dumps(
        {
            "schema_version": 1,
            "cleared": cleared,
            "findings": [
                {"file": "CRAFT.md", "severity": severity, "category": category, "description": "Found."}
                for severity, category in findings
            ],
            "message": message,
        }
    ).encode()


def _registry(*names: str) -> AuditorRegistry:
    return AuditorRegistry.model_validate(
        {"schema_version": 1, "auditors": {name: {"command": [name], "version": "1"} for name in names}}
    )


class FakeRunner(AuditorRunner):
    def __init__(self, outputs: dict[str, bytes | Exception]) -> None:
        self.outputs = outputs
        self.calls: list[tuple[str, Path, bytes, float]] = []

    def run(self, command: list[str], *, cwd: Path, stdin: bytes, timeout: float) -> bytes:
        self.calls.append((command[0], cwd, stdin, timeout))
        output = self.outputs[command[0]]
        if isinstance(output, Exception):
            raise output
        return output


def _verdict(outputs: dict[str, bytes | Exception], check=lambda: None):  # noqa: ANN001, ANN202
    runner = FakeRunner(outputs)
    return run_pipeline(_registry(*outputs), Path("/registry"), REQUEST, runner, check), runner


def test_runs_every_auditor_in_name_order_with_the_same_request() -> None:
    verdict, runner = _verdict({"zeta": _response(), "alpha": _response()})
    assert [call[0] for call in runner.calls] == ["alpha", "zeta"]
    assert {call[1:] for call in runner.calls} == {(Path("/registry"), REQUEST.model_dump_json().encode(), 500.0)}
    wire = json.loads(runner.calls[0][2])
    assert set(wire) == {"schema_version", "craft_path", "revision", "files", "destinations"}
    assert wire["craft_path"] == "/staging/run x/revision"
    assert wire["revision"] == f"sha256:{HASH}"
    assert verdict.cleared


def test_warnings_pass_and_keep_their_auditor() -> None:
    verdict, _ = _verdict({"policy": _response(True, ("warning", "owner"), message="Review.")})
    assert verdict.cleared
    [result] = verdict.results
    assert (result.auditor, result.version, result.message) == ("policy", "1", "Review.")
    assert [finding.category for finding in result.findings] == ["owner"]


@pytest.mark.parametrize(
    "blocking",
    [
        _response(False, message="Blocked the whole craft."),
        _response(False, ("critical", "secret")),
        _response(True, ("critical", "secret")),
    ],
)
def test_one_block_blocks_the_craft_and_the_rest_still_run(blocking: bytes) -> None:
    verdict, runner = _verdict({"a": blocking, "b": _response(True, ("warning", "owner"))})
    assert not verdict.cleared
    assert [call[0] for call in runner.calls] == ["a", "b"]
    assert [(result.auditor, result.blocks) for result in verdict.results] == [("a", True), ("b", False)]


@pytest.mark.parametrize(
    "failure",
    [
        AuditorExecutionError("exited with status 2"),
        b"not json",
        _response() + b"extra",
        json.dumps({"schema_version": 1, "cleared": True, "findings": [], "message": "", "auditor": "x"}).encode(),
        json.dumps(
            {
                "schema_version": 1,
                "cleared": True,
                "findings": [{"file": "other.md", "severity": "warning", "category": "c", "description": "d"}],
                "message": "",
            }
        ).encode(),
    ],
)
def test_an_execution_failure_stops_the_pipeline_without_a_verdict(failure: bytes | Exception) -> None:
    runner = FakeRunner({"a": _response(False, message="blocked"), "b": failure, "c": _response()})
    with pytest.raises(AuditorExecutionError, match="auditor 'b' failed"):
        run_pipeline(_registry("a", "b", "c"), Path("/registry"), REQUEST, runner, lambda: None)
    assert [call[0] for call in runner.calls] == ["a", "b"]


def test_a_staging_change_stops_the_pipeline_before_the_next_auditor() -> None:
    checks = []

    def check() -> None:
        checks.append(len(checks))
        if len(checks) == 1:
            raise RuntimeError("craft changed while it was being audited; audit it again")

    runner = FakeRunner({"a": _response(), "b": _response()})
    with pytest.raises(RuntimeError, match="craft changed"):
        run_pipeline(_registry("a", "b"), Path("/registry"), REQUEST, runner, check)
    assert [call[0] for call in runner.calls] == ["a"]


def test_integrity_is_checked_after_every_auditor() -> None:
    checks = []
    runner = FakeRunner({"a": _response(), "b": _response(False)})
    run_pipeline(_registry("a", "b"), Path("/registry"), REQUEST, runner, lambda: checks.append(len(runner.calls)))
    assert checks == [1, 2]


def test_two_shell_auditors_run_from_the_registry_directory(tmp_path: Path) -> None:
    directory = tmp_path / "my auditors"
    (directory / "checks").mkdir(parents=True)
    (directory / "checks" / "pass.sh").write_text(
        'echo \'{"schema_version":1,"cleared":true,"findings":[],"message":""}\'\n'
    )
    (directory / "policy.sh").write_text(
        "request=$(cat)\n"
        'case "$request" in *CRAFT.md*) ;; *) exit 9 ;; esac\n'
        'echo \'{"schema_version":1,"cleared":false,"findings":[{"file":"CRAFT.md","severity":"critical",'
        '"category":"company-policy","description":"Unapproved target."}],"message":"Policy blocked."}\'\n'
    )
    registry = AuditorRegistry.model_validate(
        {
            "schema_version": 1,
            "auditors": {
                "company-policy": {"command": ["bash", "policy.sh"], "version": "3", "timeout": 10},
                "baseline": {"command": ["bash", "checks/pass.sh"], "version": "1", "timeout": 10},
            },
        }
    )
    verdict = run_pipeline(registry, directory, REQUEST, SubprocessAuditorRunner(), lambda: None)
    assert not verdict.cleared
    assert [(result.auditor, result.cleared, result.message) for result in verdict.results] == [
        ("baseline", True, ""),
        ("company-policy", False, "Policy blocked."),
    ]
