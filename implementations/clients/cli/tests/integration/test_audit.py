"""Unit tests for csp.workflow.audit: content-keyed verdicts in vault/craft-state/ and check_audit_result."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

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


def test_run_audit_agent_sends_redacted_content(tmp_path: Path) -> None:
    craft_path = tmp_path / "craft"
    craft_path.mkdir()
    planted = ("Hunter2024!", "jira.acme.internal", "jane.doe@acme.com", "/Users/jdoe")
    (craft_path / "CRAFT.md").write_text(
        "---\nname: demo\n---\npassword=Hunter2024! on jira.acme.internal, mail jane.doe@acme.com, "
        "open /Users/jdoe/app\n"
    )
    reply = {"cleared": True, "findings": [], "message": ""}

    with patch("csp.workflow.security_auditor.run_isolated", return_value=reply) as run:
        run_audit_agent(craft_path)

    prompt = run.call_args.kwargs["prompt"]
    assert [value for value in planted if value in prompt] == []
    assert "⟦csp-host-1⟧" in prompt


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
