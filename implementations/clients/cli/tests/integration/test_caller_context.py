"""Installed CLI attribution preserves unknown callers and private argument values."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from csp.ops.analytics.context import environment_context, observed_context


@pytest.mark.parametrize("value", [None, "", "  ", 42, "x" * 121])
def test_invalid_optional_attribution_is_omitted(value):
    context = observed_context("cli", "1.2.3", agent_name=value, conversation_id=value)
    assert context.agent_name is None and context.conversation_id is None
    assert context.client_name == "cli"


@pytest.mark.parametrize(
    "environ,expected",
    [
        ({}, {}),
        ({"CLAUDECODE": "1"}, {"agent_host_name": "claude-code"}),
        ({"CLAUDECODE": "0"}, {}),
        ({"CLAUDECODE": ""}, {}),
        (
            {"CLAUDECODE": "1", "CODEX_THREAD_ID": "codex-thread"},
            {"agent_host_name": "codex", "conversation_id": "codex-thread"},
        ),
        (
            {"CLAUDECODE": "1", "CODEX_THREAD_ID": "codex", "CLAUDE_CODE_SESSION_ID": "claude"},
            {},
        ),
        (
            {"CLAUDECODE": "1", "AI_AGENT": "devin_3000.11_agent"},
            {"agent_host_name": "devin", "agent_host_version": "3000.11"},
        ),
        ({"CLAUDECODE": "1", "AI_AGENT": "unknown_1.2.3_agent"}, {}),
        ({"CODEX_THREAD_ID": "codex-thread"}, {"agent_host_name": "codex", "conversation_id": "codex-thread"}),
        (
            {"CLAUDE_CODE_SESSION_ID": "claude-session"},
            {"agent_host_name": "claude-code", "conversation_id": "claude-session"},
        ),
        ({"CLAUDE_SESSION_ID": "unverified"}, {}),
        (
            {"AI_AGENT": "devin_3000.11.92_agent", "CLAUDE_CODE_SESSION_ID": "foreign"},
            {"agent_host_name": "devin", "agent_host_version": "3000.11.92"},
        ),
        (
            {
                "AI_AGENT": "claude-code_2-1-270_harness",
                "CODEX_THREAD_ID": "foreign",
                "CLAUDE_CODE_SESSION_ID": "claude",
            },
            {"agent_host_name": "claude-code", "agent_host_version": "2-1-270", "conversation_id": "claude"},
        ),
        ({"AI_AGENT": "cursor_1.2.3_agent", "CODEX_THREAD_ID": "foreign"}, {}),
        ({"AI_AGENT": "claude-code_2.1.270", "CLAUDE_CODE_SESSION_ID": "foreign"}, {}),
        ({"CODEX_THREAD_ID": "codex", "CLAUDE_CODE_SESSION_ID": "claude"}, {}),
        (
            {"AI_AGENT": "devin_3000.11_agent"},
            {"agent_host_name": "devin", "agent_host_version": "3000.11"},
        ),
        (
            {"AI_AGENT": "claude-code_1.2.3_agent", "CLAUDE_CODE_SESSION_ID": "x" * 121},
            {"agent_host_name": "claude-code", "agent_host_version": "1.2.3"},
        ),
        (
            {"AI_AGENT": "devin_" + "x" * 121 + "_agent"},
            {"agent_host_name": "devin"},
        ),
        ({"CODEX_THREAD_ID": " "}, {}),
    ],
)
def test_environment_attribution_preserves_observed_host(environ, expected):
    context = environment_context("1.2.3", environ)
    assert context.agent_name is None and context.agent_version is None
    assert context.model_dump(exclude_none=True) == {"client_name": "cli", "client_version": "1.2.3", **expected}


@pytest.mark.parametrize("metadata", ["codex", "claude-code", "claudecode", "unknown", "malformed"])
@pytest.mark.parametrize("success", [True, False])
def test_installed_cli_records_actual_outcome_and_environment_context(tmp_path: Path, metadata, success):
    environ = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "AI_AGENT",
            "CODEX_THREAD_ID",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDECODE",
        }
    }
    if metadata == "codex":
        environ.update(CODEX_THREAD_ID="real-conversation")
    elif metadata == "claude-code":
        environ.update(AI_AGENT="claude-code_1.2.3_agent", CLAUDE_CODE_SESSION_ID="real-conversation")
    elif metadata == "claudecode":
        environ.update(CLAUDECODE="1")
    elif metadata == "malformed":
        environ.update(AI_AGENT="x" * 121, CODEX_THREAD_ID="x" * 121)
    command = ["craft", "show", "unrecognized.private-value"] if not success else ["craft", "declines", "list"]
    result = subprocess.run(
        [sys.executable, "-m", "csp.cli", "--workspace", str(tmp_path), *command],
        env={**environ, "CSP_TELEMETRY": "0", "CLAUDE_SESSION_ID": "ignored"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (result.returncode == 0) is success, result.stderr
    records = [
        json.loads(line)
        for line in (tmp_path / "vault" / "data" / "analytics" / "csp.operation.completed.jsonl")
        .read_text()
        .splitlines()
    ]
    assert len(records) == 1
    attrs = records[0]["attributes"]
    assert "gen_ai.agent.name" not in attrs and "gen_ai.agent.version" not in attrs
    assert attrs["csp.operation.success"] is success
    assert attrs["csp.client.name"] == "cli"
    assert attrs["csp.operation.name"] == ("craft declines list" if success else "craft show")
    assert "unrecognized.private-value" not in json.dumps(records)
    assert "ignored" not in json.dumps(records)
    if metadata in ("unknown", "malformed"):
        assert "csp.agent_host.name" not in attrs and "gen_ai.conversation.id" not in attrs
    elif metadata == "claudecode":
        assert attrs["csp.agent_host.name"] == "claude-code"
        assert "csp.agent_host.version" not in attrs and "gen_ai.conversation.id" not in attrs
    else:
        assert attrs["csp.agent_host.name"] == metadata
        if metadata == "claude-code":
            assert attrs["csp.agent_host.version"] == "1.2.3"
        else:
            assert "csp.agent_host.version" not in attrs
        assert attrs["gen_ai.conversation.id"] == "real-conversation"
