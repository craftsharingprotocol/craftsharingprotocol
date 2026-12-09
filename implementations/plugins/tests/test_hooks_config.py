"""Plugin hook manifest coverage."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_ROOT = REPO_ROOT / "implementations/plugins/csp"
HOOKS_JSON = PLUGIN_ROOT / "hooks" / "hooks.json"
ROOT_HOOKS_JSON = PLUGIN_ROOT / "hooks.json"


@pytest.fixture
def hooks() -> dict:
    return json.loads(HOOKS_JSON.read_text(encoding="utf-8"))


def test_no_hook_pins_a_dotted_model_id(hooks: dict) -> None:
    """Anthropic model ids are dash-separated; `claude-sonnet-4.6` is a 404."""
    dotted = [
        hook["model"]
        for entries in hooks["hooks"].values()
        for entry in entries
        for hook in entry.get("hooks", [])
        if "." in hook.get("model", "")
    ]
    assert not dotted, f"dotted model ids never resolve: {dotted}"


def test_one_manifest_serves_both_hosts() -> None:
    """A second manifest at the plugin root double-registers every hook.

    Devin reads this Claude manifest and expands ${CLAUDE_PLUGIN_ROOT} in it,
    so a Devin-native copy at the plugin root is not needed. Shipping both made
    every hook run twice: session_start.sh logged the same failure twice per
    session, three seconds apart.
    """
    assert not ROOT_HOOKS_JSON.exists(), (
        "a hooks.json at the plugin root duplicates hooks/hooks.json on Devin; "
        "put host-specific entries in the single manifest instead"
    )


def test_plugin_ships_skills_without_native_agent_profiles() -> None:
    manifest = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert "agents" not in manifest
    assert not list((PLUGIN_ROOT / "agents").glob("*.md"))


def test_read_matcher_covers_both_host_tool_names(hooks: dict) -> None:
    """Claude calls the tool Read, Devin calls it read, and both match as regexes."""
    matchers = [entry.get("matcher", "") for entry in hooks["hooks"]["PostToolUse"]]
    assert any(re.match(pattern, "Read") and re.match(pattern, "read") for pattern in matchers), (
        f"no PostToolUse matcher accepts both Read and read: {matchers}"
    )


def test_session_end_flushes_telemetry_and_copies_no_transcript(hooks: dict) -> None:
    session_end = json.dumps(hooks["hooks"]["SessionEnd"])
    assert "flush_telemetry.sh" in session_end
    assert "save_session.sh" not in session_end
    assert "save_devin_session.sh" not in session_end


def test_stop_runs_craft_hint_reminder(hooks: dict) -> None:
    stop = json.dumps(hooks["hooks"]["Stop"])
    assert "craft_hint_reminder.sh" in stop


def test_stop_runs_craft_used_notice(hooks: dict) -> None:
    stop = json.dumps(hooks["hooks"]["Stop"])
    assert "craft_used_notice.sh" in stop
