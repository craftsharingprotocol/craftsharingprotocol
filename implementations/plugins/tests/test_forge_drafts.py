"""The Forge authoring template works through the real draft-store CLI flow."""

from __future__ import annotations

import json
import os
import time

from csp.cli import app
from typer.testing import CliRunner

from conftest import PLUGIN_ROOT


def test_batch_template_can_be_created_and_reviewed_without_an_audit(tmp_path, initialized_workspace, monkeypatch):
    ws = initialized_workspace
    projects = tmp_path / "claude" / "projects"
    session = projects / "-work" / "forge-test.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(
        json.dumps({"type": "user", "sessionId": "forge-test", "message": {"content": "Review this work"}}) + "\n"
    )
    finished = time.time() - 3600
    os.utime(session, (finished, finished))
    monkeypatch.setenv("CSP_CLAUDE_SESSIONS_DIR", str(projects))
    runner = CliRunner()

    def command(*args):
        result = runner.invoke(app, ["--workspace", str(ws.root), "--output", "json", *args])
        assert result.exit_code == 0, f"{result.output}\n{result.exception}"
        return json.loads(result.stdout)

    review = command("sessions", "list", "--unprocessed")["sessions"][0]
    (draft_store,) = [entry for entry in command("status")["stores"] if entry["draft"]]
    assert draft_store.get("error") is None
    empty = runner.invoke(
        app,
        ["--workspace", str(ws.root), "--output", "json", "craft", "search", "--store", draft_store["uri"], "review"],
    )
    assert empty.exit_code == 1
    empty_report = json.loads(empty.stdout)
    assert empty_report["hits"] == empty_report["errors"] == empty_report["skipped"] == []
    authored = tmp_path / "authored"
    authored.mkdir()
    reference = (PLUGIN_ROOT / "skills/capture/extract.md").read_text()
    template = reference.split("```markdown\n", 1)[1].split("```", 1)[0]
    (authored / "CRAFT.md").write_text(template)

    created = command("craft", "create", str(authored))
    store, craft_id = created["craft_uri"].split("#")
    assert store == draft_store["uri"]
    search = command("craft", "search", "--store", store, "review-changed-content")
    assert search["hits"][0]["uri"] == created["craft_uri"]
    assert search["hits"][0]["revision"] == created["revision"]

    assert not ws.vault.craft_state_fs_provider().has_audit_records(craft_id)
    assert not command("sessions", "show", review["session"])["processed"]

    completed = command("sessions", "mark-processed", review["session"], "--revision", review["revision"])
    assert completed["processed"]
    assert (authored / "CRAFT.md").read_text() == template
    assert not (ws.vault.root / "crafts").exists()
