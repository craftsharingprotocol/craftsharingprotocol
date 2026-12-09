"""Non-live checks on the commands and environments live_sessions.py builds.

Each one guards a bug a live run found. Live runs only catch them when
someone pays for one, so these check the recipe itself, with
subprocess.run stubbed out and no agent host needed.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import live_sessions

LEAKED = {
    "CLAUDECODE": "1",
    "CLAUDE_SESSION_ID": "outer",
    "CLAUDE_CODE_SESSION_ID": "outer",
    "CLAUDE_CODE_ENTRYPOINT": "cli",
    "AI_AGENT": "claude-code_outer",
    "CODEX_THREAD_ID": "outer-codex-thread",
}


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict]:
    """Every subprocess.run call live_sessions makes, recorded instead of run."""
    calls: list[dict] = []

    def fake_run(cmd, **kwargs):
        calls.append({"cmd": list(cmd), **kwargs})
        return subprocess.CompletedProcess(cmd, 0, "", "")

    # A fake HOME keeps _isolated_devin_env from copying real Devin
    # credentials, and an API key keeps _claude_auth_env off the keychain.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    for key, value in LEAKED.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(live_sessions, "require", lambda host: f"/fake/bin/{host.binary}")
    monkeypatch.setattr(live_sessions.subprocess, "run", fake_run)
    return calls


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project


def test_devin_session_strips_parent_host_attribution(captured: list[dict], tmp_path: Path) -> None:
    live_sessions.session(live_sessions.DEVIN, _project(tmp_path), "hi")

    env = captured[-1]["env"]
    assert not [k for k in env if k.startswith("CLAUDE") or k in {"AI_AGENT", "CODEX_THREAD_ID"}]


def test_claude_session_keeps_claude_code_variables(captured: list[dict], tmp_path: Path) -> None:
    live_sessions.session(live_sessions.CLAUDE, _project(tmp_path), "hi")

    env = captured[-1]["env"]
    assert env["CLAUDECODE"] == "1"
    assert env["CLAUDE_CONFIG_DIR"].startswith(str(tmp_path))


def test_devin_manifest_run_strips_parent_host_attribution(captured: list[dict], tmp_path: Path) -> None:
    live_sessions.run_manifest(live_sessions.DEVIN, tmp_path, [], devin_ancestor=tmp_path / "devin")

    env = captured[-1]["env"]
    assert not [k for k in env if k.startswith("CLAUDE") and k != "CLAUDE_PLUGIN_ROOT"]
    assert "AI_AGENT" not in env
    assert "CODEX_THREAD_ID" not in env


@pytest.mark.parametrize("host", [live_sessions.CLAUDE, live_sessions.DEVIN], ids=lambda h: h.name)
def test_session_resolves_csp_from_this_worktree_first(captured: list[dict], tmp_path: Path, host) -> None:
    live_sessions.session(host, _project(tmp_path), "hi")

    path = captured[-1]["env"]["PATH"].split(os.pathsep)
    assert path[0] == str(live_sessions.CSP_CLI_BIN_DIR)


@pytest.mark.parametrize("host", [live_sessions.CLAUDE, live_sessions.DEVIN], ids=lambda h: h.name)
def test_manifest_run_resolves_csp_from_this_worktree_first(captured: list[dict], tmp_path: Path, host) -> None:
    live_sessions.run_manifest(host, tmp_path, [], devin_ancestor=tmp_path / "devin")

    path = captured[-1]["env"]["PATH"].split(os.pathsep)
    assert path[0] == str(live_sessions.CSP_CLI_BIN_DIR)


def test_devin_session_grants_exec_and_exports_a_transcript(captured: list[dict], tmp_path: Path) -> None:
    live_sessions.session(live_sessions.DEVIN, _project(tmp_path), "hi")

    cmd = captured[-1]["cmd"]
    config = json.loads(Path(cmd[cmd.index("--config") + 1]).read_text())
    assert "exec" in config["permissions"]["allow"]
    assert "--export" in cmd[: cmd.index("--")]


def test_devin_isolation_points_the_session_end_hook_at_its_own_agent_logs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env = live_sessions.isolated_env(live_sessions.DEVIN, tmp_path)

    assert env["DEVIN_AGENT_LOGS_DIR"] == str(Path(env["XDG_DATA_HOME"]) / "devin" / "cli" / "agent_logs")
