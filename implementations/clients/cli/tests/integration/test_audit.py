"""Unit tests for csp.workflow.audit: content-keyed verdicts in vault/craft-state/ and check_audit_result."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from csp.formats.craft_state import StageAuditOutput
from csp.providers.isolated_agent.runner import IsolatedAgentError
from csp.workflow.security_auditor import AuditCollectResult, _audit_verdict, run_audit_agent
from csp.workspace import Workspace
from tests.craft_helpers import CRAFT_ID as _CRAFT_ID


def _ws(tmp_path: Path) -> Workspace:
    return Workspace(root=tmp_path / ".csp")


def test_run_audit_agent_invokes_the_packaged_runner_without_tools(tmp_path: Path) -> None:
    craft_path = tmp_path / "craft"
    finding = {"file": "CRAFT.md", "severity": "warning", "category": "policy", "description": "Check"}
    reply = {"cleared": True, "findings": [finding], "message": "Reviewed"}

    with patch("csp.workflow.security_auditor.run_isolated", return_value=reply) as run:
        result = run_audit_agent(craft_path, AuditCollectResult(content=""))

    assert result.cleared is True
    assert [item.category for item in result.findings] == ["policy"] and result.message == "Reviewed"
    assert run.call_args.args == ("audit",)
    assert run.call_args.kwargs["add_dirs"] == [str(craft_path)]
    assert run.call_args.kwargs["prompt"].startswith(f"craft_path: {craft_path}\ncollected: ")
    assert "allowed_tools" not in run.call_args.kwargs


def test_run_audit_agent_names_each_destination_with_its_observed_scope(tmp_path: Path) -> None:
    from csp_sdk.backend import StoreAudience

    from csp.formats.sharing import SharingConditions

    digest = "sha256:" + "a" * 64
    destinations = {
        "csp+https://github.com/org/team": SharingConditions(
            store_metadata_digest=digest, store_audience=StoreAudience(scope="shared")
        ),
        "csp+https://github.com/org/open": SharingConditions(store_metadata_digest=digest),
    }
    reply = {"cleared": True, "findings": [], "message": ""}

    with patch("csp.workflow.security_auditor.run_isolated", return_value=reply) as run:
        run_audit_agent(tmp_path, AuditCollectResult(content=""), destinations=destinations)

    last = run.call_args.kwargs["prompt"].splitlines()[-1]
    assert last == (
        'destinations: [{"store": "csp+https://github.com/org/open", "scope": null}, '
        '{"store": "csp+https://github.com/org/team", "scope": "shared"}]'
    )


def test_run_audit_agent_sends_no_destination_for_local_use(tmp_path: Path) -> None:
    reply = {"cleared": True, "findings": [], "message": ""}

    with patch("csp.workflow.security_auditor.run_isolated", return_value=reply) as run:
        run_audit_agent(tmp_path, AuditCollectResult(content=""))

    assert run.call_args.kwargs["prompt"].splitlines()[-1] == "destinations: []"


def test_an_agent_error_reply_is_an_infrastructure_failure(tmp_path: Path) -> None:
    craft_path = tmp_path / "craft"
    craft_path.mkdir()
    (craft_path / "CRAFT.md").write_text("---\nname: demo\n---\nBody\n")
    reply = {"cleared": False, "error": "EPERM creating session-env"}

    with (
        patch("csp.workflow.security_auditor.run_isolated", return_value=reply),
        pytest.raises(RuntimeError, match="infrastructure failure.*EPERM"),
    ):
        _audit_verdict(craft_path, None, {})


def test_a_reply_without_a_verdict_is_rejected(tmp_path: Path) -> None:
    with (
        patch("csp.workflow.security_auditor.run_isolated", return_value={"craft_path": str(tmp_path)}),
        pytest.raises(RuntimeError, match="invalid audit-agent response"),
    ):
        run_audit_agent(tmp_path / "craft", AuditCollectResult(content=""))


def _audit_claude_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str) -> StageAuditOutput:
    """Audit a craft through the real runner, with *reply* as the final message of a stand-in ``claude``."""
    craft_path = tmp_path / "craft"
    craft_path.mkdir()
    (craft_path / "CRAFT.md").write_text("---\nname: demo\n---\nBody\n")
    envelope = tmp_path / "envelope.json"
    envelope.write_text(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": reply}))
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text(f"#!/bin/sh\ncat >/dev/null\ncat '{envelope}'\n")
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{claude.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CSP_AGENT_HOST", "claude")
    monkeypatch.setenv("CSP_WORKSPACE", str(tmp_path / ".csp"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused")
    return _audit_verdict(craft_path, None, {})


def _finding_json(severity: str, description: str) -> str:
    return json.dumps(
        {"file": "CRAFT.md", "severity": severity, "category": "credential-access", "description": description}
    )


def test_a_blocking_verdict_closed_early_still_blocks_with_every_finding(tmp_path, monkeypatch):
    reply = (
        f'{{"cleared": false, "findings": [{_finding_json("critical", "password")}]}}, '
        f'{_finding_json("warning", "host")}, {_finding_json("warning", "path")}], "message": "Blocked."}}'
    )
    verdict = _audit_claude_reply(tmp_path, monkeypatch, reply)

    assert verdict.cleared is False
    assert [item.description for item in verdict.findings] == ["password", "host", "path"]


def test_a_critical_finding_after_an_early_close_blocks_a_cleared_verdict(tmp_path, monkeypatch):
    reply = (
        f'{{"cleared": true, "findings": [{_finding_json("warning", "host")}]}}, '
        f'{_finding_json("critical", "password")}], "message": ""}}'
    )
    verdict = _audit_claude_reply(tmp_path, monkeypatch, reply)

    assert verdict.cleared is False
    assert [item.description for item in verdict.findings] == ["host", "password"]


def test_an_object_after_the_verdict_that_is_not_a_finding_is_rejected(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="invalid audit-agent response"):
        _audit_claude_reply(tmp_path, monkeypatch, '{"cleared": true, "findings": []} {"note": "one more thing"}')


def test_a_failed_isolated_run_surfaces_its_detail(tmp_path: Path) -> None:
    with (
        patch("csp.workflow.security_auditor.run_isolated", side_effect=IsolatedAgentError("host not installed")),
        pytest.raises(RuntimeError, match="host not installed"),
    ):
        run_audit_agent(tmp_path / "craft", AuditCollectResult(content=""))


def test_has_audit_records_ignores_legacy_verdicts(tmp_path):
    state_provider = _ws(tmp_path).vault.craft_state_fs_provider()
    legacy = state_provider.directory / _CRAFT_ID / "audits" / "publication" / f"{'a' * 64}.yaml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("cleared: false\nmessage: old\n")

    assert not state_provider.has_audit_records(_CRAFT_ID)


# ---------------------------------------------------------------------------
# Blocked verdict
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Passing audit
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# A corrupt verdict file is an infrastructure failure, not "not audited"
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Verdicts are keyed by content
# ---------------------------------------------------------------------------
