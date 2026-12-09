"""Tests for the input containment in the packaged isolated agent runner.

The caller-supplied manifest selects an isolated operation. Its procedure is a package
resource the caller cannot replace, and is read as text before the child starts. These tests
drive the real runner with a stubbed host to check selection, containment, and literal loading.
Only audit and clean are accepted.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

# Captures the --system-prompt-file the runner assembles, so a test can assert
# on what an expansion actually put in front of the agent.
_CLAUDE_STUB = """#!/usr/bin/env python3
import json, sys

argv = sys.argv[1:]
body = ""
if "--system-prompt-file" in argv:
    with open(argv[argv.index("--system-prompt-file") + 1], encoding="utf-8") as handle:
        body = handle.read()
with open("__CAPTURE__", "w", encoding="utf-8") as handle:
    handle.write(body)
sys.stdin.read()
print(json.dumps([{"type": "result", "subtype": "success", "result": "{}"}]))
"""


def _manifest(agent: str, **extra: object) -> str:
    return json.dumps({"agent": agent, "add_dirs": [], "prompt": "probe", **extra})


def _job_line(stdout: str) -> dict:
    return json.loads(stdout.splitlines()[0])


@pytest.fixture
def claude_stub(bin_dir: Path, tmp_path: Path) -> Path:
    """Stub `claude` on PATH. Returns the path it captures its system prompt to."""
    capture = tmp_path / "captured-sysprompt.md"
    target = bin_dir / "claude"
    target.write_text(_CLAUDE_STUB.replace("__CAPTURE__", str(capture)), encoding="utf-8")
    target.chmod(target.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return capture


@pytest.fixture
def agent_env() -> dict[str, str]:
    """Env pinning the runner to Claude, with auth pre-set so it never reaches for the platform credential store."""
    return {"ANTHROPIC_API_KEY": "test-key", "CSP_AGENT_HOST": "claude"}


# ---------------------------------------------------------------------------
# Agent name
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "/tmp/evil",  # noqa: S108 -- an absolute value discards the agents/ prefix entirely
        "../../../CLAUDE",
        "..",
        "agents/../../CLAUDE",
        "audit;id",
        "Audit",
        "audit ",
    ],
)
def test_rejects_malformed_agent_name(run_isolated_agent, agent_env: dict[str, str], name: str) -> None:
    result = run_isolated_agent(stdin=_manifest(name), env=agent_env)

    assert result.returncode == 1
    assert "invalid agent name" in result.stderr


def test_rejects_non_string_agent_name(run_isolated_agent, agent_env: dict[str, str]) -> None:
    result = run_isolated_agent(
        stdin=json.dumps({"agent": ["audit"], "add_dirs": [], "prompt": "probe"}), env=agent_env
    )

    assert result.returncode == 1
    assert "invalid agent name" in result.stderr


def test_rejects_well_formed_but_unshipped_agent_name(run_isolated_agent, agent_env: dict[str, str]) -> None:
    result = run_isolated_agent(stdin=_manifest("no-such-agent"), env=agent_env)

    assert result.returncode == 1
    assert "unknown agent" in result.stderr
    assert "audit" in result.stderr


@pytest.mark.parametrize("name", ["audit", "clean"])
def test_accepts_shipped_agent_name(
    run_isolated_agent, claude_stub: Path, agent_env: dict[str, str], name: str
) -> None:
    result = run_isolated_agent(stdin=_manifest(name), env=agent_env)

    assert result.returncode == 0, result.stderr
    assert _job_line(result.stdout)["exit"] == 0


@pytest.mark.parametrize("name", ["audit", "clean"])
def test_the_host_receives_the_packaged_procedure_verbatim(
    run_isolated_agent, claude_stub: Path, agent_env: dict[str, str], name: str
) -> None:
    from csp.providers.isolated_agent.runner import _resolve_procedure

    result = run_isolated_agent(stdin=_manifest(name), env=agent_env)

    assert result.returncode == 0, result.stderr
    assert claude_stub.read_text(encoding="utf-8") == _resolve_procedure(name)
