"""Unit tests for the isolated agent runner's agent-host detection.

Deliberate exception to this directory's usual "exercise scripts as real
subprocesses, don't import them" convention (see conftest.py's module
docstring): host detection is pure logic, not shell orchestration around the
`csp` CLI, and fabricating a real ancestor process literally named e.g.
"devin" to exercise the ancestry tier through a subprocess is unreliable on
macOS -- a renamed copy of a system binary loses its code signature and gets
killed before it runs. Importing the module directly and injecting the
ancestry list tests the matching logic without needing a real OS process at
all. The CLI-level surface (--detect-host, --list-hosts) still gets
subprocess coverage below, since that is the actual contract callers depend
on.

See docs/plans/todo/2026-09-16-devin-write-side-support.md ("Decided:
agent-host detection") for the full design rationale.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from csp.providers.isolated_agent import runner

ria = runner

_AGENT_HOST_ENV = ("AI_AGENT", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CSP_AGENT_HOST")


@pytest.fixture(autouse=True)
def _no_inherited_agent_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test names the agent host it wants. It never inherits the one running pytest."""
    for key in _AGENT_HOST_ENV:
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# Tier 1: AI_AGENT vendor prefix
# ---------------------------------------------------------------------------


def test_ai_agent_recognizes_claude_code() -> None:
    assert ria._detect_host_from_ai_agent({"AI_AGENT": "claude-code_2.1.270_agent"}) == "claude"


def test_ai_agent_recognizes_claude_code_harness_role() -> None:
    assert ria._detect_host_from_ai_agent({"AI_AGENT": "claude-code_2.1.270_harness"}) == "claude"


def test_ai_agent_recognizes_devin() -> None:
    assert ria._detect_host_from_ai_agent({"AI_AGENT": "devin_3000-11-92_agent"}) == "devin"


def test_ai_agent_unrecognized_vendor_returns_none() -> None:
    # A vendor CSP doesn't know about -- including a future host that
    # hasn't been added to _AI_AGENT_VENDORS yet -- falls through to tier 2
    # rather than being misidentified.
    assert ria._detect_host_from_ai_agent({"AI_AGENT": "cursor_9.9.9_agent"}) is None


def test_ai_agent_absent_returns_none() -> None:
    assert ria._detect_host_from_ai_agent({}) is None


# ---------------------------------------------------------------------------
# Tier 2: process ancestry
# ---------------------------------------------------------------------------


def test_ancestry_finds_devin_binary() -> None:
    assert ria._detect_host_from_ancestry(["python3", "devin", "bash", "zsh"]) == "devin"


def test_ancestry_finds_claude_binary() -> None:
    assert ria._detect_host_from_ancestry(["node", "claude", "zsh"]) == "claude"


def test_ancestry_matches_basename_not_full_path() -> None:
    # ps -o comm= reports full paths on macOS (e.g. /usr/local/bin/devin);
    # the production code basenames before comparing.
    assert ria._detect_host_from_ancestry(["/opt/devin/bin/devin", "zsh"]) == "devin"


def test_ancestry_matches_claude_by_full_path() -> None:
    assert ria._detect_host_from_ancestry(["/usr/local/bin/claude", "zsh"]) == "claude"


def test_ancestry_ignores_a_host_name_in_a_parent_directory() -> None:
    assert ria._detect_host_from_ancestry(["/opt/devin/bin/python3", "/Users/x/claude/bin/node"]) is None


def test_ancestry_no_known_binary_returns_none() -> None:
    assert ria._detect_host_from_ancestry(["python3", "bash", "zsh", "launchd"]) is None


def test_ancestry_empty_returns_none() -> None:
    assert ria._detect_host_from_ancestry([]) is None


# ---------------------------------------------------------------------------
# detect_host(): tier ordering and the "no signal" failure
# ---------------------------------------------------------------------------


def test_detect_host_prefers_ai_agent_over_ancestry(monkeypatch: pytest.MonkeyPatch) -> None:
    # Even with "devin" in the injected ancestry, an unambiguous AI_AGENT
    # signal wins -- this is what makes tier 1 the cheap, extensible path
    # rather than dead code always shadowed by tier 2.
    monkeypatch.setenv("AI_AGENT", "claude-code_2.1.270_agent")
    assert ria.detect_host(ancestry=["devin", "bash"]) == "claude"


def test_detect_host_falls_back_to_ancestry_when_ai_agent_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_AGENT", raising=False)
    assert ria.detect_host(ancestry=["python3", "devin", "bash"]) == "devin"


def test_detect_host_raises_with_no_signal_at_all(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_AGENT", raising=False)
    monkeypatch.delenv("CSP_AGENT_HOST", raising=False)
    monkeypatch.setattr(ria.shutil, "which", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="No supported agent host is running or installed"):
        ria.detect_host(ancestry=[])


@pytest.mark.parametrize(
    ("env", "host"),
    [
        ({"CODEX_THREAD_ID": "thread"}, "codex"),
        ({"CLAUDE_CODE_SESSION_ID": "session"}, "claude"),
        ({"CLAUDECODE": "1"}, "claude"),
        ({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "session"}, "claude"),
        ({"CLAUDECODE": "0"}, None),
        ({"CODEX_THREAD_ID": "  "}, None),
        ({"CODEX_THREAD_ID": "thread", "CLAUDECODE": "1"}, None),
        ({}, None),
    ],
)
def test_session_markers_name_one_running_host(env: dict[str, str], host: str | None) -> None:
    assert ria._detect_host_from_session(env) == host


def test_detect_host_reads_codex_session_before_ancestry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_AGENT", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "thread")
    assert ria.detect_host(ancestry=["devin"]) == "codex"


def test_detect_host_falls_back_to_an_installed_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AI_AGENT", raising=False)
    for name in ("devin", "codex"):
        binary = tmp_path / name
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
    monkeypatch.setattr(ria, "_search_path", lambda env=None: str(tmp_path))
    assert ria.detect_host(ancestry=[]) == "codex"


# ---------------------------------------------------------------------------
# Override: $CSP_AGENT_HOST
# ---------------------------------------------------------------------------


def test_override_recognizes_a_known_host() -> None:
    assert ria._detect_host_from_override({"CSP_AGENT_HOST": "devin"}) == "devin"


def test_override_absent_or_blank_returns_none() -> None:
    assert ria._detect_host_from_override({}) is None
    assert ria._detect_host_from_override({"CSP_AGENT_HOST": "  "}) is None


def test_override_unknown_value_raises_instead_of_falling_through() -> None:
    with pytest.raises(RuntimeError, match="Unsupported agent host 'cursor'"):
        ria._detect_host_from_override({"CSP_AGENT_HOST": "cursor"})


@pytest.mark.parametrize("host", ["cursor", "", "unknown"])
def test_unknown_host_cannot_dispatch_to_claude(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setattr(ria, "detect_host", lambda: host)
    monkeypatch.setattr(ria.subprocess, "run", lambda *a, **k: pytest.fail("an unsupported host must not launch"))
    result = ria.run_one({"agent": "audit"}, 1, lambda: pytest.fail("no workspace is needed"))
    assert result["exit"] == 1
    assert result["error"] == f"Unsupported agent host {host!r}"


def test_unknown_scratch_host_cannot_dispatch_to_devin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ria.subprocess, "run", lambda *a, **k: pytest.fail("an unsupported host must not launch"))
    result = ria._run_one_scratch(
        {}, "haiku", "Read", "audit", [], 1, host="cursor", agent_workspace=lambda: nullcontext(tmp_path)
    )
    assert result["exit"] == 1
    assert result["error"] == "Unsupported agent host 'cursor'"


def test_detect_host_prefers_override_over_ai_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CSP_AGENT_HOST", "devin")
    monkeypatch.setenv("AI_AGENT", "claude-code_2.1.270_agent")
    assert ria.detect_host(ancestry=["claude"]) == "devin"


def _fake_which(installed: set[str]):
    return lambda binary, path=None: f"/fake/bin/{binary}" if binary in installed else None


def test_search_path_appends_install_dirs_to_a_minimal_path() -> None:
    searched = ria._search_path({"PATH": "/usr/bin"}).split(os.pathsep)
    assert searched[0] == "/usr/bin"
    assert str(Path.home() / ".local" / "bin") in searched


def test_host_binary_uses_the_resolved_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ria.shutil, "which", _fake_which({"claude"}))
    assert ria._host_binary("claude") == "/fake/bin/claude"
    assert ria._host_binary("devin") == "devin"


# ---------------------------------------------------------------------------
# CLI surface: --detect-host / --list-hosts (subprocess, the real contract)
# ---------------------------------------------------------------------------


def test_cli_detect_host_reports_claude() -> None:
    env = {**os.environ, "AI_AGENT": "claude-code_2.1.270_agent"}
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "csp.workflow.isolated_agent", "--detect-host"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "claude"


# No CLI-level "no signal" test: tier 2 reads real process ancestry, and this
# suite is normally run from inside a real Claude Code session (per this
# repo's own documented practice), which genuinely has "claude" as an
# ancestor of any subprocess it spawns -- there's no ambient env this test
# could construct that reliably has *no* signal without the ancestor-binary
# trick test_devin_dispatch.py uses. test_detect_host_raises_with_no_signal_at_all
# above already covers this deterministically via dependency injection.


def test_cli_list_hosts_prints_the_host_binary_table() -> None:
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "csp.workflow.isolated_agent", "--list-hosts"],
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"claude": "claude", "codex": "codex", "devin": "devin"}


def test_codex_host_detection() -> None:
    assert ria._detect_host_from_override({"CSP_AGENT_HOST": "codex"}) == "codex"
    assert ria._detect_host_from_ai_agent({"AI_AGENT": "codex_1.0_agent"}) == "codex"
    assert ria._detect_host_from_ancestry(["/usr/local/bin/codex", "zsh"]) == "codex"
