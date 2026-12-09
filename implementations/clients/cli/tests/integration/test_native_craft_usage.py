"""Craft show records verified content delivery and eligible telemetry."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from csp import cli as cli_module
from csp.cli import app
from csp.formats.craft_state import StageAuditOutput
from csp.workflow.telemetry import send_telemetry
from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from tests.config_helpers import write_config
from tests.fakes import FixedClock
from tests.fetch_helpers import NOTES, SCRIPT, URI, connection


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    for key in (
        "AI_AGENT",
        "CODEX_THREAD_ID",
        "CLAUDECODE",
        "CLAUDE_SESSION_ID",
        "CLAUDE_CODE_SESSION_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        "csp.workflow.security_auditor._audit_verdict",
        lambda *args, **kwargs: StageAuditOutput(cleared=True, message="", findings=[]),
    )
    write_config(
        tmp_path,
        "servers.yml",
        yaml.safe_dump({"servers": {"gh": {"uri_prefixes": ["csp+https://"], "command": ["serve"]}}}),
    )
    return Workspace(root=tmp_path)


@pytest.mark.parametrize("session_id", [None, "caller-session"])
@pytest.mark.parametrize("telemetry", [True, False])
@pytest.mark.parametrize("output", ["json", "plain", "rich"])
def test_show_records_verified_revision_and_observed_context(workspace, monkeypatch, session_id, telemetry, output):
    _, digest, _ = connection(monkeypatch)
    monkeypatch.setenv("CSP_TELEMETRY", "1" if telemetry else "0")
    if session_id:
        monkeypatch.setenv("CODEX_THREAD_ID", session_id)
    result = CliRunner().invoke(
        app, ["--workspace", str(workspace.root), "--output", output, "craft", "show", str(URI)]
    )
    assert result.exit_code == 0, result.output
    assert "Retry carefully." in result.stdout
    if output == "json":
        payload = json.loads(result.stdout)
        assert payload["craft_text"] == "Retry carefully.\n"
        assert payload["name"] == "retry-helper"
        assert set(payload["asset_paths"]) == {SCRIPT, NOTES}
    records = list(workspace.events.load("csp.craft.loaded"))
    assert len(records) == 1
    assert (records[0].attributes.craft_uri, records[0].attributes.craft_id, records[0].attributes.conversation_id) == (
        f"{URI}@{digest}",
        URI.id,
        session_id,
    )
    assert records[0].schema_version == 4
    assert records[0].attributes.client_name == "cli"
    queued = list(TelemetryQueueFileSystemProvider(workspace.cache).load())
    assert [entry["event_id"] for entry in queued] == ([records[0].event_id] if telemetry else [])


@pytest.mark.parametrize("fault", ["storage", "session"])
def test_analytics_faults_do_not_interrupt_show(workspace, monkeypatch, fault):
    connection(monkeypatch)
    session_id = "s" * 121 if fault == "session" else "known"
    monkeypatch.setenv("CODEX_THREAD_ID", session_id)
    if fault == "storage":

        def fail(*args):
            raise OSError("disk full")

        monkeypatch.setattr(AnalyticsEventsFileSystemProvider, "append", fail)
    result = CliRunner().invoke(
        app, ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["craft_text"] == "Retry carefully.\n"
    records = list(workspace.events.load("csp.craft.loaded"))
    assert len(records) == (0 if fault == "storage" else 1)
    assert not records or records[0].attributes.conversation_id is None


@pytest.mark.parametrize("telemetry", [False, True])
@pytest.mark.parametrize("selected", [[], ["CRAFT.md"], ["CRAFT.md", NOTES], [NOTES]])
def test_show_records_only_delivered_entrypoint(workspace, monkeypatch, telemetry, selected):
    _, digest, _ = connection(
        monkeypatch, body="Use {{csp_pref.region}}.\n", preferences=[{"key": "region", "acquire": "Ask for region"}]
    )
    monkeypatch.setenv("CSP_TELEMETRY", "1" if telemetry else "0")
    workspace.vault.craft_state_fs_provider().write_preferences(
        URI, {"region": "us"}, confirmed={"region": "Ask for region"}
    )
    args = ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)]
    for path in selected:
        args += ["--file", path]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    if not selected:
        assert payload["craft_text"] == "Use us.\n"
        assert payload["preferences"] == [{"key": "region", "value": "us", "acquire": "Ask for region"}]
        assert payload["files"] == []
    else:
        assert payload["craft_text"] == ""
        assert [file["path"] for file in payload["files"]] == selected
        if "CRAFT.md" in selected:
            assert "Use us." in payload["files"][0]["text"]
        else:
            assert payload["preferences"] == []
    delivered = not selected or "CRAFT.md" in selected
    records = list(workspace.events.load("csp.craft.loaded"))
    assert len(records) == int(delivered)
    if delivered:
        assert (
            records[0].attributes.craft_uri,
            records[0].attributes.craft_id,
            records[0].attributes.conversation_id,
        ) == (f"{URI}@{digest}", URI.id, None)
    assert len(list(TelemetryQueueFileSystemProvider(workspace.cache).load())) == int(delivered and telemetry)


@pytest.mark.parametrize("file_args", [[], ["--file", "CRAFT.md"]])
@pytest.mark.parametrize("preview", [False, True])
def test_unresolved_or_preview_show_does_not_record_delivery(workspace, monkeypatch, file_args, preview):
    connection(
        monkeypatch, body="Use {{csp_pref.region}}", preferences=[{"key": "region", "acquire": "Ask for region"}]
    )
    args = ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI), *file_args]
    if preview:
        args.append("--preview")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == ("preview" if preview else "preferences_required")
    if preview and file_args:
        assert "Use {{csp_pref.region}}" in payload["files"][0]["text"]
    elif preview:
        assert payload["craft_text"] == "Use {{csp_pref.region}}"
    else:
        assert payload["craft_text"] == "" and payload["files"] == []
    if preview:
        assert payload["preferences"] == []
    else:
        assert payload["preferences"][0]["value"] is None
    assert list(workspace.events.load("csp.craft.loaded")) == []


@pytest.mark.parametrize("failure", ["blocked", "invalid-content", "invalid-file", "missing-document", "output"])
def test_show_failures_do_not_record_content_delivery(workspace, monkeypatch, failure):
    connection(
        monkeypatch,
        body="{{csp_pref.undeclared}}" if failure == "invalid-content" else "Retry carefully.\n",
        missing_document=failure == "missing-document",
    )
    monkeypatch.setenv("CSP_TELEMETRY", "1")
    if failure == "blocked":
        monkeypatch.setattr(
            "csp.workflow.security_auditor._audit_verdict",
            lambda *args, **kwargs: StageAuditOutput(cleared=False, message="Blocked", findings=[]),
        )
    if failure == "output":

        def fail(*args):
            raise OSError("output closed")

        monkeypatch.setattr("csp.commands.crafts_rpc_cmd.emit_json", fail)
    args = ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)]
    if failure == "invalid-file":
        args += ["--file", "missing.md"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code != 0
    assert list(workspace.events.load("csp.craft.loaded")) == []
    assert list(TelemetryQueueFileSystemProvider(workspace.cache).load()) == []


@pytest.mark.parametrize("telemetry", [False, True])
@pytest.mark.parametrize("blocked", [False, True])
def test_cli_entrypoint_records_show_outcome_and_delivery(workspace, monkeypatch, telemetry, blocked):
    _, digest, _ = connection(monkeypatch)
    monkeypatch.setenv("CSP_TELEMETRY", "1" if telemetry else "0")
    monkeypatch.setattr(cli_module, "WORKSPACE", workspace.root)
    monkeypatch.setattr("csp.workspace.events.Events._start_sender", lambda self: None)
    monkeypatch.setattr(
        "sys.argv", ["csp", "--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)]
    )
    if blocked:
        monkeypatch.setattr(
            "csp.workflow.security_auditor._audit_verdict",
            lambda *args, **kwargs: StageAuditOutput(cleared=False, message="Blocked", findings=[]),
        )

    with pytest.raises(SystemExit) as completed:
        cli_module.run()

    assert completed.value.code == int(blocked)
    (operation,) = workspace.events.load("csp.operation.completed")
    assert operation.attributes.operation_name == "craft show"
    assert operation.attributes.operation_success is not blocked
    deliveries = list(workspace.events.load("csp.craft.loaded"))
    assert len(deliveries) == int(not blocked)
    if not blocked:
        assert deliveries[0].attributes.craft_uri == f"{URI}@{digest}"
    queued = list(TelemetryQueueFileSystemProvider(workspace.cache).load())
    expected_ids = {event.event_id for event in [operation, *deliveries]} if telemetry else set()
    assert {entry["event_id"] for entry in queued} == expected_ids


def test_unattributed_shows_roll_up_without_inventing_sessions(workspace, monkeypatch):
    connection(monkeypatch)
    monkeypatch.setenv("CSP_TELEMETRY", "1")
    for _ in range(2):
        result = CliRunner().invoke(
            app, ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)]
        )
        assert result.exit_code == 0, result.output
    assert all(record.attributes.conversation_id is None for record in workspace.events.load("csp.craft.loaded"))
    assert all(not stats.session_ids for stats in workspace.usage.load().values())
    tomorrow = Workspace(root=workspace.root, clock=FixedClock(datetime.now(timezone.utc) + timedelta(days=1)))
    batches = []
    report = send_telemetry(tomorrow, {"CSP_TELEMETRY": "1"}, send=batches.append)
    assert report.events_sent == 1
    event = batches[0]["batch"][0]
    assert event["event"] == "csp.craft.loaded"
    assert event["properties"]["csp.craft.id"] == URI.id
    assert event["properties"]["csp.agg.count"] == 2
    assert str(URI) not in json.dumps(batches)
    assert "Retry carefully." not in json.dumps(batches)
    assert list(TelemetryQueueFileSystemProvider(workspace.cache).load()) == []


@pytest.mark.parametrize("selected", [[], ["CRAFT.md"]])
@pytest.mark.parametrize(
    "environ,expected",
    [
        ({}, {}),
        ({"CLAUDECODE": "1"}, {"csp.agent_host.name": "claude-code"}),
        (
            {"CODEX_THREAD_ID": "codex-thread"},
            {"csp.agent_host.name": "codex", "gen_ai.conversation.id": "codex-thread"},
        ),
        (
            {"AI_AGENT": "claude-code_2.1.270_agent", "CLAUDE_CODE_SESSION_ID": "claude-session"},
            {
                "csp.agent_host.name": "claude-code",
                "csp.agent_host.version": "2.1.270",
                "gen_ai.conversation.id": "claude-session",
            },
        ),
        ({"CODEX_THREAD_ID": "codex-thread", "CLAUDE_CODE_SESSION_ID": "claude-session"}, {}),
        ({"AI_AGENT": "unrecognized_1.2.3_agent", "CODEX_THREAD_ID": "foreign"}, {}),
    ],
)
def test_cli_show_records_native_host_context_without_guessing_profile(
    workspace, monkeypatch, selected, environ, expected
):
    _, digest, _ = connection(monkeypatch)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    args = ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)]
    for path in selected:
        args += ["--file", path]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    if selected:
        assert "Retry carefully." in payload["files"][0]["text"]
    else:
        assert payload["craft_text"] == "Retry carefully.\n"
    (record,) = workspace.events.load("csp.craft.loaded")
    attributes = record.attributes.model_dump(by_alias=True, exclude_none=True)
    assert record.event_name == "csp.craft.loaded"
    assert attributes["csp.craft.uri"] == f"{URI}@{digest}"
    assert {
        key: value
        for key, value in attributes.items()
        if key
        in {
            "csp.agent_host.name",
            "csp.agent_host.version",
            "gen_ai.conversation.id",
            "gen_ai.agent.name",
            "gen_ai.agent.version",
        }
    } == expected
