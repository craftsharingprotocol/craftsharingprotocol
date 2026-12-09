"""Initialization readiness reports preserve structured findings across render modes."""

from __future__ import annotations

import json
from unittest import mock

from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from csp.commands import init_cmd
from csp.workflow.health import HealthCheck, Severity
from csp.workflow.init import InitCheckResult

runner = CliRunner()
_text = st.text(max_size=500).map(lambda value: value.replace("\x1b", ""))
_long_text = st.text(min_size=1000, max_size=5000).map(lambda value: value.replace("\x1b", ""))
_findings = st.lists(
    st.builds(
        HealthCheck,
        id=_text,
        severity=st.sampled_from(list(Severity)),
        message=_text | _long_text,
        fix_command=st.none() | _text,
        interactive=st.booleans(),
    ),
    max_size=25,
)


@given(findings=_findings, target=st.sampled_from(["workspace", "plugin"]))
@settings(max_examples=50, deadline=None)
def test_check_json_preserves_findings_and_ready_exit_status(findings: list[HealthCheck], target: str) -> None:
    report = InitCheckResult(findings=findings)
    with (
        mock.patch("csp.commands.init_cmd.get_workspace", return_value=object()),
        mock.patch(f"csp.workflow.init.check_{target}", return_value=report),
    ):
        result = runner.invoke(init_cmd.app, ["--output", "json", target, "--check"])

    assert result.exit_code == (0 if report.ready else 1), result.output
    assert json.loads(result.output) == report.model_dump(mode="json", exclude_none=True)


@given(findings=_findings, target=st.sampled_from(["workspace", "plugin"]))
@settings(max_examples=50, deadline=None)
def test_check_plain_renders_findings_without_crashing(findings: list[HealthCheck], target: str) -> None:
    report = InitCheckResult(findings=findings)
    with (
        mock.patch("csp.commands.init_cmd.get_workspace", return_value=object()),
        mock.patch(f"csp.workflow.init.check_{target}", return_value=report),
    ):
        result = runner.invoke(init_cmd.app, ["--output", "plain", target, "--check"])

    assert result.exit_code == (0 if report.ready else 1), result.output
    if report.ready:
        assert "CSP setup is ready." in result.output
    else:
        assert result.output
