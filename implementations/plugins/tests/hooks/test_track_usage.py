"""Tests for implementations/plugins/csp/hooks/track_usage.sh.

The hook owns Claude Code's event shape and nothing else. It turns a tool event
into a declared plugin skill name and relative resource and hands that to `csp analytics record`.
Everything downstream (the opt-in gate and the rollup) belongs to the CLI,
so these tests assert only what the hook decides and what it invokes.

PostToolUse output is not surfaced, so the hook is silent by design and these
assertions read the stubbed csp invocations instead of stdout.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_STUB = """#!/usr/bin/env python3
import json, sys
with open({log!r}, "a", encoding="utf-8") as out:
    out.write(json.dumps([sys.argv[1:], sys.stdin.read()]) + "\\n")
"""


class CspStub:
    """A ``csp`` on PATH that records its argv instead of doing anything.

    conftest's ``fake_cmd`` matches responses by argv prefix but does not record
    the invocation, and these tests need the payload the hook actually built.
    """

    def __init__(self, log: Path) -> None:
        self._log = log

    def calls(self) -> list[tuple[list[str], str]]:
        if not self._log.exists():
            return []
        return [json.loads(line) for line in self._log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def payloads(self) -> list[tuple[str, dict]]:
        """``(event_name, payload)`` for each ``record`` invocation, in order."""
        out: list[tuple[str, dict]] = []
        for argv, stdin in self.calls():
            if "record" not in argv:
                continue
            assert argv[argv.index("--payload") + 1] == "-"
            out.append((argv[argv.index("record") + 1], json.loads(stdin)))
        return out


@pytest.fixture
def csp(bin_dir: Path, tmp_path: Path) -> CspStub:
    log = tmp_path / "csp-calls.jsonl"
    target = bin_dir / "csp"
    target.write_text(_STUB.format(log=str(log)), encoding="utf-8")
    target.chmod(0o755)
    return CspStub(log)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / ".csp"
    (root / "vault" / "crafts").mkdir(parents=True)
    return root


@pytest.fixture
def plugin_root(tmp_path: Path) -> Path:
    root = tmp_path / "plugin"
    (root / "skills" / "csp").mkdir(parents=True)
    (root / "skills" / "csp" / "SKILL.md").write_text("---\nname: csp\n---\n# Router\n")
    (root / "skills" / "craft").mkdir()
    (root / "skills" / "craft" / "SKILL.md").write_text("---\nname: craft\n---\n# Daily cycle\n")
    return root


def _env(workspace: Path, plugin_root: Path) -> dict[str, str]:
    return {"CSP_WORKSPACE": str(workspace), "CLAUDE_PLUGIN_ROOT": str(plugin_root)}


def _run(run_script, workspace: Path, plugin_root: Path, event: dict):
    return run_script("hooks/track_usage.sh", stdin=json.dumps(event), env=_env(workspace, plugin_root))


# -- skill reads -------------------------------------------------------------


@pytest.mark.parametrize(
    ("relative", "name", "resource"),
    [
        ("skills/csp/usage.md", "csp", "usage.md"),
        ("skills/csp/SKILL.md", "csp", "SKILL.md"),
        ("skills/craft/audit.md", "craft", "audit.md"),
        ("skills/craft/references/checks.md", "craft", "references/checks.md"),
    ],
)
def test_reading_a_skill_file_reports_its_declared_name_and_relative_resource(
    relative: str, name: str, resource: str, csp: CspStub, run_script, workspace: Path, plugin_root: Path
) -> None:
    target = plugin_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.name != "SKILL.md":
        target.write_text("# skill\n", encoding="utf-8")

    result = _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": str(target)}})

    assert result.returncode == 0
    assert csp.payloads() == [("csp.skill.read", {"gen_ai.skill.name": name, "gen_ai.skill.resource.name": resource})]


def test_devin_lowercase_read_reports_skill_usage(csp: CspStub, run_script, workspace: Path, plugin_root: Path) -> None:
    target = plugin_root / "skills" / "csp" / "SKILL.md"

    result = _run(run_script, workspace, plugin_root, {"tool_name": "read", "tool_input": {"file_path": str(target)}})

    assert result.returncode == 0
    assert csp.payloads() == [
        (
            "csp.skill.read",
            {"gen_ai.skill.name": "csp", "gen_ai.skill.resource.name": "SKILL.md"},
        )
    ]


@pytest.mark.parametrize("session", [None, "", "  ", 42, [], "x" * 121, "actual-session", "é" * 120])
def test_hook_only_forwards_valid_observed_conversation(session, csp, run_script, workspace, plugin_root):
    target = plugin_root / "skills/csp/SKILL.md"
    result = _run(
        run_script,
        workspace,
        plugin_root,
        {"tool_name": "Read", "session_id": session, "tool_input": {"file_path": str(target)}},
    )
    assert result.returncode == 0
    ((kind, attributes),) = csp.payloads()
    assert kind == "csp.skill.read"
    if isinstance(session, str) and session.strip() and len(session) <= 120:
        assert attributes["gen_ai.conversation.id"] == session
    else:
        assert "gen_ai.conversation.id" not in attributes


def test_csp_plugin_root_takes_precedence(
    csp: CspStub, run_script, workspace: Path, plugin_root: Path, tmp_path: Path
) -> None:
    target = plugin_root / "skills" / "csp" / "SKILL.md"

    result = run_script(
        "hooks/track_usage.sh",
        stdin=json.dumps({"tool_name": "read", "tool_input": {"file_path": str(target)}}),
        env={
            "CSP_WORKSPACE": str(workspace),
            "CSP_PLUGIN_ROOT": str(plugin_root),
            "CLAUDE_PLUGIN_ROOT": str(tmp_path / "wrong-plugin"),
        },
    )

    assert result.returncode == 0
    assert csp.payloads() == [
        (
            "csp.skill.read",
            {"gen_ai.skill.name": "csp", "gen_ai.skill.resource.name": "SKILL.md"},
        )
    ]


def test_a_file_outside_both_trees_reports_nothing(
    csp: CspStub, run_script, workspace: Path, plugin_root: Path
) -> None:

    result = _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": "/etc/passwd"}})

    assert result.returncode == 0
    assert csp.payloads() == []


def test_a_non_markdown_skill_asset_reports_nothing(
    csp: CspStub, run_script, workspace: Path, plugin_root: Path
) -> None:
    asset = plugin_root / "skills" / "csp" / "diagram.png"
    asset.write_bytes(b"\x89PNG")

    result = _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": str(asset)}})

    assert result.returncode == 0
    assert csp.payloads() == []


def test_a_tilde_prefixed_claude_plugin_root_still_matches_skill_reads(
    csp: CspStub, run_script, isolated_home: Path
) -> None:
    plugin_root = isolated_home / "plugin"
    target = plugin_root / "skills" / "csp" / "usage.md"
    target.parent.mkdir(parents=True)
    (target.parent / "SKILL.md").write_text("---\nname: csp\n---\n")
    if target.name != "SKILL.md":
        target.write_text("# skill\n", encoding="utf-8")

    result = run_script(
        "hooks/track_usage.sh",
        stdin=json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(target)}}),
        env={"CSP_WORKSPACE": str(isolated_home / ".csp"), "CLAUDE_PLUGIN_ROOT": "~/plugin"},
    )

    assert result.returncode == 0
    assert csp.payloads() == [
        (
            "csp.skill.read",
            {"gen_ai.skill.name": "csp", "gen_ai.skill.resource.name": "usage.md"},
        )
    ]


# -- Bash tool calls are ignored -----------------------------------------
#
# This hook does not register for Bash at all. This only guards against a
# stray or misconfigured invocation.


def test_a_bash_tool_event_reports_nothing(csp: CspStub, run_script, workspace: Path, plugin_root: Path) -> None:
    event = {
        "tool_name": "Bash",
        "session_id": "s2",
        "tool_input": {"command": "csp craft show <CraftUri>"},
        "tool_response": {"stdout": "# skill", "stderr": ""},
    }

    result = _run(run_script, workspace, plugin_root, event)

    assert result.returncode == 0
    assert csp.payloads() == []


# -- degradation -------------------------------------------------------------


def test_missing_csp_is_silent(run_script, workspace: Path, plugin_root: Path) -> None:
    """No csp on PATH at all: the csp fixture is deliberately not requested."""
    result = _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": "/x"}})

    assert result.returncode == 0
    assert result.stdout == ""


def test_empty_or_malformed_stdin_is_silent(csp: CspStub, run_script, workspace: Path, plugin_root: Path) -> None:

    for stdin in ("", "{not json", "[]"):
        result = run_script("hooks/track_usage.sh", stdin=stdin, env=_env(workspace, plugin_root))
        assert result.returncode == 0, stdin

    assert csp.payloads() == []


def test_an_unrelated_tool_reports_nothing(csp: CspStub, run_script, workspace: Path, plugin_root: Path) -> None:

    result = _run(run_script, workspace, plugin_root, {"tool_name": "Write", "tool_input": {"file_path": "/x"}})

    assert result.returncode == 0
    assert csp.payloads() == []


def test_one_invocation_at_most_per_event(csp: CspStub, run_script, workspace: Path, plugin_root: Path) -> None:
    """A single plugin skill read must not spawn two csp processes."""
    skill = plugin_root / "skills" / "csp" / "SKILL.md"

    _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": str(skill)}})

    assert len(csp.payloads()) == 1


@pytest.mark.parametrize("declaration", ["custom-name", '"custom-name"', "'custom-name'"])
def test_declared_name_is_independent_of_directory_name(declaration, csp, run_script, workspace, plugin_root) -> None:
    skill = plugin_root / "skills/csp/SKILL.md"
    skill.write_text(f"---\nname: {declaration}\n---\n# Instructions\n")
    result = _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": str(skill)}})
    assert result.returncode == 0
    assert csp.payloads()[0][1]["gen_ai.skill.name"] == "custom-name"


@pytest.mark.parametrize("metadata", ["# No frontmatter", "---\ndescription: only\n---", "---\nname: []\n---"])
def test_missing_or_invalid_skill_name_is_not_guessed(metadata, csp, run_script, workspace, plugin_root) -> None:
    skill = plugin_root / "skills/csp/SKILL.md"
    skill.write_text(metadata)
    _run(run_script, workspace, plugin_root, {"tool_name": "Read", "tool_input": {"file_path": str(skill)}})
    assert csp.payloads() == []


def test_every_shipped_skill_reports_its_declared_name(csp, run_script, workspace) -> None:
    import yaml

    root = Path(__file__).resolve().parents[2] / "csp"
    expected = []
    for skill in sorted((root / "skills").glob("*/SKILL.md")):
        name = yaml.safe_load(skill.read_text().split("---", 2)[1])["name"]
        _run(run_script, workspace, root, {"tool_name": "Read", "tool_input": {"file_path": str(skill)}})
        expected.append(
            (
                "csp.skill.read",
                {"gen_ai.skill.name": name, "gen_ai.skill.resource.name": "SKILL.md"},
            )
        )
    assert csp.payloads() == expected


@pytest.mark.parametrize(
    "identity,expected",
    [
        ("claude-code_2.1.270_agent", {"csp.agent_host.name": "claude-code", "csp.agent_host.version": "2.1.270"}),
        ("devin_3000.11_agent", {"csp.agent_host.name": "devin", "csp.agent_host.version": "3000.11"}),
        ("", {}),
        ("unrecognized_1.2.3_agent", {}),
    ],
)
@pytest.mark.parametrize("agent_type", [None, "csp:extract-agent", "", 42, "x" * 121])
def test_hook_records_otel_attributes_through_real_cli(
    real_csp, run_script, csp_workspace, plugin_root, identity, expected, agent_type
) -> None:
    from csp.workspace import Workspace
    from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider

    target = plugin_root / "skills/craft/audit.md"
    target.write_text("# Private instruction content\n")
    result = run_script(
        "hooks/track_usage.sh",
        stdin=json.dumps(
            {
                "tool_name": "Read",
                "session_id": "hook-session",
                "agent_type": agent_type,
                "tool_input": {"file_path": str(target)},
            }
        ),
        env={
            **_env(csp_workspace, plugin_root),
            "AI_AGENT": identity,
            "CODEX_THREAD_ID": "",
            "CLAUDE_CODE_SESSION_ID": "stale-environment-session" if expected else "",
            "CSP_TELEMETRY": "1",
        },
    )
    assert result.returncode == 0
    (record,) = Workspace(root=csp_workspace).events.load("csp.skill.read")
    event = record.model_dump(by_alias=True, exclude_none=True)
    assert event["attributes"]["gen_ai.skill.name"] == "craft"
    assert event["attributes"]["gen_ai.skill.resource.name"] == "audit.md"
    attributes = event["attributes"]
    assert "csp.client.version" not in attributes
    assert attributes["gen_ai.conversation.id"] == "hook-session"
    for key in ("csp.agent_host.name", "csp.agent_host.version"):
        assert attributes.get(key) == expected.get(key)
    assert attributes.get("gen_ai.agent.name") == ("csp:extract-agent" if agent_type == "csp:extract-agent" else None)
    assert "gen_ai.agent.version" not in attributes
    (queued,) = TelemetryQueueFileSystemProvider(Workspace(root=csp_workspace).cache).load()
    assert queued["event_id"] == event["event_id"]
    assert "Private instruction content" not in json.dumps(event)
    assert str(plugin_root) not in json.dumps(event)
