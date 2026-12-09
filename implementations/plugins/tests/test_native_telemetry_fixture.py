"""Native live-test fixtures must exercise the supported CLI without an agent."""

import json
from pathlib import Path

from csp.cli import app
from csp.workspace import Workspace
from typer.testing import CliRunner

from live_sessions import read_stream, seeded_workspace
from test_live_telemetry import _telemetry_prompt


def test_native_fixture_show_and_direct_read_have_distinct_semantics(tmp_path, monkeypatch, isolated_home):
    monkeypatch.setattr(Path, "home", lambda: isolated_home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(isolated_home / ".claude"))
    for key in (
        "AI_AGENT",
        "CODEX_THREAD_ID",
        "CLAUDECODE",
        "CLAUDE_SESSION_ID",
        "CLAUDE_CODE_SESSION_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    workspace = seeded_workspace(tmp_path)
    assert not (isolated_home / ".claude").exists()
    ws = Workspace(root=workspace)
    entries = {entry.name: entry for entry in ws.draft_store_fs_provider().catalog()}
    assert len(entries) == 2
    assert read_stream(workspace, "csp.craft.loaded") == []
    entry = entries["hello-world-craft"]
    pinned = f"{entry.uri}@{entry.default_revision_digest}"
    assert pinned in _telemetry_prompt(workspace, tmp_path / "plugin.md")
    result = CliRunner().invoke(app, ["--workspace", str(workspace), "--output", "json", "craft", "show", pinned])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["craft_text"] == "Use bounded retries.\n"
    reader = entries["reader-craft"]
    reader_path = (
        ws.draft_store_fs_provider().path()
        / ".csp_store"
        / "crafts"
        / reader.uri.id
        / "revisions"
        / reader.default_revision_digest.removeprefix("sha256:")
        / "CRAFT.md"
    )
    assert "Use bounded retries" in reader_path.read_text()
    usage = read_stream(workspace, "csp.craft.loaded")
    assert len(usage) == 1
    assert usage[0]["attributes"]["csp.craft.uri"] == pinned
    assert "gen_ai.conversation.id" not in usage[0]["attributes"]
