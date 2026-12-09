"""``csp analytics record`` and ``csp telemetry send`` at the CLI boundary."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.events import AnalyticsEvent
from csp.ops.analytics.definitions import EVENT_ID_RE
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from csp.workspace.workspace import Workspace
from tests.analytics_helpers import URI
from tests.config_helpers import write_config
from tests.fakes import FixedClock

runner = CliRunner()

ANALYTICS_ID = "analytics_0123456789abcdef0123456789abcdef"
CLI_PROPS = {"csp.operation.name": "status", "csp.client.name": "cli", "csp.operation.success": True}


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace whose ``config.yml`` governs telemetry, as it does in production.

    conftest sets ``CSP_TELEMETRY=0`` for the whole suite so no test can emit.
    That override outranks ``config.yml``, so these tests would otherwise assert
    against a permanently disabled pipeline and pass for the wrong reason. It is
    dropped here; every test below either opts out via config or uses
    ``--dry-run``, so nothing in this file can reach the network.
    """
    monkeypatch.delenv("CSP_TELEMETRY", raising=False)
    for key in ("AI_AGENT", "CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "csp"
    root.mkdir()
    write_config(root, "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n", encoding="utf-8")
    cache = root / ".cache"
    cache.mkdir()
    (root / "vault" / "data" / "analytics").mkdir(parents=True)
    (root / "vault" / "data" / "analytics" / "id").write_text(ANALYTICS_ID, encoding="utf-8")
    return root


def _run(ws: Path, *args: str, stdin: str | None = None):
    return runner.invoke(app, ["--workspace", str(ws), *args], input=stdin)


# -- record --------------------------------------------------------------


def test_record_records_and_queues_when_telemetry_is_on(ws: Path) -> None:
    result = _run(ws, "--output", "json", "analytics", "record", "csp.operation.completed", stdin=json.dumps(CLI_PROPS))

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["event_name"] == "csp.operation.completed"
    assert EVENT_ID_RE.fullmatch(payload["event_id"])

    cache = Workspace(root=ws).cache
    records = list(
        AnalyticsEventsFileSystemProvider(Workspace(root=ws).analytics_dir, "csp.operation.completed").load()
    )
    assert len(records) == 1
    assert all(
        records[0].model_dump(by_alias=True, exclude_none=True)["attributes"][key] == value
        for key, value in CLI_PROPS.items()
    )

    queued = list(TelemetryQueueFileSystemProvider(cache).load())
    assert [e["event_id"] for e in queued] == [payload["event_id"]]


def test_record_accepts_an_inline_payload(ws: Path) -> None:
    result = _run(
        ws,
        "analytics",
        "record",
        "csp.skill.read",
        "--payload",
        json.dumps({"gen_ai.skill.name": "csp", "gen_ai.skill.resource.name": "usage.md"}),
    )

    assert result.exit_code == 0, result.output
    records = list(AnalyticsEventsFileSystemProvider(Workspace(root=ws).analytics_dir, "csp.skill.read").load())
    assert records[0].model_dump(by_alias=True, exclude_none=True)["attributes"]["gen_ai.skill.name"] == "csp"
    assert (
        records[0].model_dump(by_alias=True, exclude_none=True)["attributes"]["gen_ai.skill.resource.name"]
        == "usage.md"
    )


@pytest.mark.parametrize(
    "supplied,expected",
    [
        (
            {},
            {
                "csp.agent_host.name": "claude-code",
                "csp.agent_host.version": "2.1.270",
                "gen_ai.conversation.id": "environment-session",
            },
        ),
        (
            {"gen_ai.conversation.id": "hook-session"},
            {
                "csp.agent_host.name": "claude-code",
                "csp.agent_host.version": "2.1.270",
                "gen_ai.conversation.id": "hook-session",
            },
        ),
        (
            {"csp.agent_host.name": "codex"},
            {"csp.agent_host.name": "codex"},
        ),
        (
            {
                "csp.agent_host.name": "codex",
                "csp.agent_host.version": "1.2.3",
                "gen_ai.conversation.id": "supplied-session",
                "csp.client.version": "plugin-version",
            },
            {
                "csp.agent_host.name": "codex",
                "csp.agent_host.version": "1.2.3",
                "gen_ai.conversation.id": "supplied-session",
                "csp.client.version": "plugin-version",
            },
        ),
        (
            {"gen_ai.conversation.id": None},
            {"csp.agent_host.name": "claude-code", "csp.agent_host.version": "2.1.270"},
        ),
        (
            {"gen_ai.agent.name": "csp:extract-agent"},
            {
                "gen_ai.agent.name": "csp:extract-agent",
                "csp.agent_host.name": "claude-code",
                "csp.agent_host.version": "2.1.270",
                "gen_ai.conversation.id": "environment-session",
            },
        ),
    ],
)
def test_record_attributes_reader_from_observed_host(ws, monkeypatch, supplied, expected):
    monkeypatch.setenv("AI_AGENT", "claude-code_2.1.270_agent")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "environment-session")
    props = {
        "gen_ai.skill.name": "csp-craft",
        "gen_ai.skill.resource.name": "audit.md",
        **supplied,
    }
    result = _run(ws, "analytics", "record", "csp.skill.read", stdin=json.dumps(props))
    assert result.exit_code == 0, result.output
    cache = Workspace(root=ws).cache
    (record,) = AnalyticsEventsFileSystemProvider(Workspace(root=ws).analytics_dir, "csp.skill.read").load()
    assert record.model_dump(by_alias=True, exclude_none=True)["attributes"] == {
        "gen_ai.skill.name": "csp-craft",
        "gen_ai.skill.resource.name": "audit.md",
        "enduser.pseudo.id": ANALYTICS_ID,
        **expected,
    }
    (queued,) = TelemetryQueueFileSystemProvider(cache).load()
    assert queued["event_id"] == record.event_id


def test_record_rejects_an_unknown_event_name(ws: Path) -> None:
    result = _run(ws, "analytics", "record", "unknown.event", stdin="{}")

    assert result.exit_code == 2
    assert "unknown event name" in result.output
    assert "csp.operation.completed" in result.output, "the error must name the valid events"


def test_record_rejects_a_malformed_craft_uri(ws: Path) -> None:
    result = _run(
        ws,
        "analytics",
        "record",
        "csp.craft.loaded",
        stdin=json.dumps({"csp.craft.uri": "broken", "csp.craft.id": "craft_4z3gq4mysx9j79mr9dby5grfgq"}),
    )

    assert result.exit_code == 2, result.output
    assert "invalid event attributes" in result.output
    workspace = Workspace(root=ws)
    assert list(workspace.events.load("csp.craft.loaded")) == []
    assert list(TelemetryQueueFileSystemProvider(workspace.cache).load()) == []


def test_record_rejects_undeclared_properties(ws: Path) -> None:
    """The boundary that keeps arbitrary hook content out of anything PostHog sees."""
    result = _run(
        ws,
        "analytics",
        "record",
        "csp.operation.completed",
        stdin=json.dumps({**CLI_PROPS, "argv": "/private/token"}),
    )

    assert result.exit_code == 2
    assert "argv" in result.output
    assert "/private/token" not in result.output, "the rejected value must not be echoed back"
    assert not (ws / ".cache" / "analytics" / "cli_command.jsonl").exists()


def test_record_rejects_a_value_outside_the_kinds_vocabulary(ws: Path) -> None:
    result = _run(
        ws, "analytics", "record", "csp.operation.completed", stdin=json.dumps({**CLI_PROPS, "surface": "invented"})
    )

    assert result.exit_code == 2
    assert "surface" in result.output


def test_record_rejects_a_non_object_payload(ws: Path) -> None:
    result = _run(ws, "analytics", "record", "csp.operation.completed", stdin="[1, 2, 3]")

    assert result.exit_code == 2
    assert "JSON object" in result.output


def test_record_rejects_malformed_json(ws: Path) -> None:
    result = _run(ws, "analytics", "record", "csp.operation.completed", stdin="{not json")

    assert result.exit_code == 2
    assert "not valid JSON" in result.output


def test_record_caps_payload_size_before_parsing(ws: Path) -> None:
    from csp.commands.analytics_cmd import MAX_PAYLOAD_BYTES

    result = _run(ws, "analytics", "record", "csp.operation.completed", stdin="x" * (MAX_PAYLOAD_BYTES + 1))

    assert result.exit_code == 2
    assert "exceeds" in result.output


def test_record_caps_payload_size_by_bytes_not_characters(ws: Path) -> None:
    """A multibyte payload below the character limit can exceed the byte limit."""
    from csp.commands.analytics_cmd import MAX_PAYLOAD_BYTES

    payload = "é" * (MAX_PAYLOAD_BYTES // 2 + 10)
    assert len(payload) < MAX_PAYLOAD_BYTES < len(payload.encode("utf-8"))

    result = _run(ws, "analytics", "record", "csp.operation.completed", stdin=payload)

    assert result.exit_code == 2
    assert "exceeds" in result.output


def test_record_accepts_maximum_utf8_agent_host_and_profile_attributes(ws: Path) -> None:
    props = {
        "gen_ai.skill.name": "🛠" * 200,
        "gen_ai.skill.resource.name": "🛠" * 200,
        **{
            key: "🛠" * 120
            for key in (
                "csp.client.version",
                "csp.agent_host.name",
                "csp.agent_host.version",
                "gen_ai.agent.name",
                "gen_ai.agent.version",
                "gen_ai.conversation.id",
            )
        },
    }
    result = _run(ws, "analytics", "record", "csp.skill.read", stdin=json.dumps(props, ensure_ascii=False))
    assert result.exit_code == 0, result.output
    (record,) = AnalyticsEventsFileSystemProvider(Workspace(root=ws).analytics_dir, "csp.skill.read").load()
    assert record.model_dump(by_alias=True, exclude_none=True)["attributes"] == {
        **props,
        "enduser.pseudo.id": ANALYTICS_ID,
    }


def test_record_records_locally_even_when_telemetry_is_off(ws: Path) -> None:
    write_config(ws, "config.yml", "telemetry:\n  enabled: false\n", encoding="utf-8")

    result = _run(ws, "analytics", "record", "csp.operation.completed", stdin=json.dumps(CLI_PROPS))

    assert result.exit_code == 0, result.output
    cache = Workspace(root=ws).cache
    assert (
        len(list(AnalyticsEventsFileSystemProvider(Workspace(root=ws).analytics_dir, "csp.operation.completed").load()))
        == 1
    )
    assert list(TelemetryQueueFileSystemProvider(cache).load()) == [], "egress is gated, collection is not"


# -- send-telemetry ----------------------------------------------------------


def test_send_telemetry_with_nothing_pending_succeeds(ws: Path) -> None:
    result = _run(ws, "telemetry", "send", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "No telemetry pending" in result.output


def test_send_telemetry_json_output_reports_counts(ws: Path) -> None:
    stream = AnalyticsEventsFileSystemProvider(Workspace(root=ws).analytics_dir, "csp.operation.completed")
    queue = TelemetryQueueFileSystemProvider(Workspace(root=ws).cache)
    for i in range(3):
        event_id = f"evt_{i:032d}"
        stream.append(
            AnalyticsEvent.model_validate(
                {
                    "schema_version": 4,
                    "event_id": event_id,
                    "event_name": "csp.operation.completed",
                    "timestamp": "2026-08-16T01:00:00.000Z",
                    "attributes": {**CLI_PROPS, "enduser.pseudo.id": ANALYTICS_ID},
                }
            )
        )
        queue.append(event_name="csp.operation.completed", event_id=event_id, date="2026-08-16")

    result = _run(ws, "--output", "json", "telemetry", "send", "--dry-run")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["events_sent"] == 1
    assert payload["by_event_name"] == {"csp.operation.completed": 1}
    assert payload["dry_run"] is True


def test_send_telemetry_reports_when_telemetry_is_disabled(ws: Path) -> None:
    write_config(ws, "config.yml", "telemetry:\n  enabled: false\n", encoding="utf-8")

    result = _run(ws, "telemetry", "send")

    assert result.exit_code == 0, result.output
    assert "disabled" in result.output.lower()


def test_send_telemetry_exits_zero_even_with_an_unusable_workspace(tmp_path: Path) -> None:
    """A flush with nothing to do, or nowhere to look, is success and not failure."""
    result = runner.invoke(app, ["--workspace", str(tmp_path / "absent"), "telemetry", "send"])

    assert result.exit_code == 0, result.output


def test_background_worker_uses_selected_workspace(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = []
    monkeypatch.setattr("csp.telemetry_sender.start_telemetry_sender", started.append)
    result = _run(ws, "telemetry", "send", "--background")
    assert result.exit_code == 0, result.output
    assert started == [ws]
    invalid = _run(ws, "telemetry", "send", "--background", "--dry-run")
    assert invalid.exit_code != 0
    assert started == [ws]


def test_manual_delivery_failure_is_actionable(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from csp.workflow.telemetry import SendReport

    monkeypatch.setattr(
        "csp.commands.telemetry_cmd.send_telemetry", lambda *args, **kwargs: SendReport(error="offline")
    )
    result = _run(ws, "--output", "json", "telemetry", "send")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "offline"


def test_consent_transition_sends_only_new_events_and_keeps_all_craft_history(ws):
    from csp_sdk.model import CraftUri

    from csp.workflow.telemetry import send_telemetry

    yesterday = Workspace(root=ws, clock=FixedClock(datetime(2026, 8, 16, tzinfo=timezone.utc)))
    events = yesterday.events_for({})
    before = events.record_craft_load(CraftUri.parse(URI))
    queue = TelemetryQueueFileSystemProvider(yesterday.cache)
    assert [entry["event_id"] for entry in queue.load()] == [before]

    disabled = _run(ws, "telemetry", "disable")
    assert disabled.exit_code == 0, disabled.output
    assert list(queue.load()) == []
    during = events.record_craft_load(CraftUri.parse(URI))
    assert list(queue.load()) == []

    enabled = _run(ws, "telemetry", "enable")
    assert enabled.exit_code == 0, enabled.output
    assert list(queue.load()) == []
    after = events.record_craft_load(CraftUri.parse(URI))
    assert [entry["event_id"] for entry in queue.load()] == [after]
    repeated = _run(ws, "telemetry", "enable")
    assert repeated.exit_code == 0, repeated.output
    assert [entry["event_id"] for entry in queue.load()] == [after]

    today = Workspace(root=ws, clock=FixedClock(datetime(2026, 8, 17, tzinfo=timezone.utc)))
    batches = []
    sent = send_telemetry(today, {}, send=batches.append)
    assert sent.error is None and sent.events_sent == 1
    assert batches[0]["batch"][0]["properties"]["csp.agg.count"] == 1
    assert list(queue.load()) == []
    assert [record.event_id for record in today.events.load("csp.craft.loaded")] == [before, during, after]
    usage = _run(ws, "--output", "json", "usage")
    assert usage.exit_code == 0, usage.output
    assert json.loads(usage.stdout)["crafts"][0]["loads"] == 3


@pytest.mark.parametrize("override,enabled", [(None, False), ("1", True), ("0", False)])
def test_telemetry_status_explains_effective_setting(ws, monkeypatch, override, enabled):
    if override is not None:
        monkeypatch.setenv("CSP_TELEMETRY", override)
    result = _run(ws, "--output", "json", "telemetry", "disable")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "enabled": enabled,
        "setting_source": "CSP_TELEMETRY" if override is not None else "config.yml",
        "notice_current": True,
        "pending_events": 0,
    }
