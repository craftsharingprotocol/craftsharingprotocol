"""Unexpected CLI failures become sanitized, consent-gated daily diagnostics."""

import json
import socket
from datetime import datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema import ValidationError as SchemaValidationError

from csp import cli
from csp.formats.craft_loaded import CraftLoadedEvent
from csp.formats.error_report import ErrorException, ErrorFrame, ErrorReport
from csp.formats.events import CallerContext, EventAttributes
from csp.ops.analytics.aggregation import aggregate
from csp.ops.analytics.definitions import resolve_event_definition
from csp.ops.analytics.errors import error_fingerprint
from csp.providers.posthog import _sanitize_error, capture_error, error_properties
from csp.workflow.config import set_telemetry_enabled
from csp.workflow.telemetry import send_telemetry
from csp.workspace import Workspace
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from csp_cli_tools.schemas import workspace_schema
from tests.analytics_helpers import usage_record
from tests.config_helpers import config_file
from tests.fakes import FixedClock

IDENTITY = "analytics_0123456789abcdef0123456789abcdef"
ENV = {"CSP_ANALYTICS_ID": IDENTITY}
CONTEXT = CallerContext(
    client_name="cli", client_version="0.14.0", agent_host_name="claude-code", agent_host_version="2.1.270"
)


@pytest.fixture(autouse=True)
def no_sdk_network(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("SDK capture must not open a network connection")

    monkeypatch.setattr(socket, "create_connection", deny)


def workspace(root: Path, day: int = 16) -> Workspace:
    root.mkdir(exist_ok=True)
    config = config_file(root, "config.yml")
    if not config.exists():
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("telemetry:\n  enabled: true\n  notice: 1\n")
    return Workspace(root=root, clock=FixedClock(datetime(2026, 8, day, tzinfo=timezone.utc)))


def failure(*, line: int = 3, message: str = "SECRET", chained: bool = False) -> Exception:
    namespace = {"__name__": "csp.workflow.example", "message": message}
    body = "\n" * (line - 1) + "raise ValueError(message)"
    if chained:
        body = (
            "try:\n"
            + "\n" * (line - 2)
            + "    raise ValueError(message)\nexcept ValueError as e:\n    raise RuntimeError(message) from e"
        )
    try:
        exec(compile(body, "/private/SECRET/csp/workflow/example.py", "exec"), namespace)  # noqa: S102
    except Exception as exc:
        return exc
    raise AssertionError("expected a failure")


def record(ws: Workspace, report: ErrorReport, **context) -> str:
    event_id = ws.events_for(ENV).record(
        "csp.error.captured",
        attributes=EventAttributes(
            **CONTEXT.model_copy(update=context).model_dump(exclude_none=True),
            error_report=report,
            error_fingerprint=error_fingerprint(report),
            operation_name="sessions import",
        ),
    )
    assert event_id is not None
    return event_id


def sample() -> ErrorReport:
    report = capture_error(failure())
    assert report is not None
    return report


def test_real_sdk_preserves_cause_and_owned_frames_without_content():
    report = capture_error(failure(chained=True))
    assert report is not None
    assert [exc.type for exc in report.exceptions] == ["RuntimeError", "ValueError"]
    assert report.exceptions[-1].source == "cause"
    assert report.exceptions[-1].parent_id == report.exceptions[0].exception_id
    assert report.exceptions[-1].frames == (
        ErrorFrame(module="csp.workflow.example", filename="csp/workflow/example.py", function="<module>", lineno=3),
    )
    encoded = report.model_dump_json()
    assert "SECRET" not in encoded and "/private" not in encoded
    assert "context_line" not in encoded and "locals" not in encoded
    assert error_properties(report)["$exception_list"][-1]["mechanism"]["type"] == "chained"


def test_sdk_callback_failure_drops_report(monkeypatch):
    def broken(*args):
        raise RuntimeError("sanitizer failed")

    monkeypatch.setattr("csp.providers.posthog._sanitize_error", broken)
    assert capture_error(failure()) is None


def test_large_sdk_report_is_bounded_and_keeps_the_root_failure():
    frame = {"module": "csp." + "a" * 100, "function": "b" * 100, "lineno": 42, "abs_path": "/SECRET"}
    raw = [
        {
            "type": "ValueError",
            "value": "SECRET",
            "mechanism": {"exception_id": i, **({"parent_id": i - 1, "source": "cause"} if i else {})},
            "stacktrace": {"frames": [frame] * 40},
        }
        for i in range(12)
    ]
    report = _sanitize_error(raw)
    assert report.truncated and len(report.exceptions) == 8
    assert len(report.model_dump_json().encode()) <= 4096
    assert report.exceptions[-1].exception_id == 11
    assert report.exceptions[-1].frames[-1].lineno == 42
    ids = {exc.exception_id for exc in report.exceptions}
    assert all(exc.parent_id is None or exc.parent_id in ids for exc in report.exceptions)
    assert "SECRET" not in report.model_dump_json()


def test_package_initializer_paths_remain_package_relative():
    report = _sanitize_error(
        [
            {
                "type": "ImportError",
                "mechanism": {"exception_id": 0},
                "stacktrace": {
                    "frames": [
                        {
                            "module": "csp.workflow",
                            "filename": "/private/SECRET/csp/workflow/__init__.py",
                            "function": "<module>",
                            "lineno": 3,
                        }
                    ]
                },
            }
        ]
    )
    assert report.exceptions[0].frames[0].filename == "csp/workflow/__init__.py"
    assert "SECRET" not in report.model_dump_json()


def test_exception_groups_preserve_member_relationships_and_distinguish_failures():
    reports = [
        capture_error(ExceptionGroup("SECRET", [error, TimeoutError("PRIVATE")]))
        for error in [ValueError("FIRST"), TypeError("SECOND")]
    ]
    assert all(reports)
    first, second = reports
    assert first.exceptions[0].is_exception_group
    assert [exc.source for exc in first.exceptions[1:]] == ["member", "member"]
    assert error_fingerprint(first) != error_fingerprint(second)
    assert "SECRET" not in first.model_dump_json()


@pytest.mark.parametrize("field,value", [("type", "SECRET /path"), ("extra", "PRIVATE")])
def test_diagnostic_schema_rejects_free_text_and_unknown_keys(field, value):
    document = sample().model_dump()
    document["exceptions"][0][field] = value
    with pytest.raises(ValueError):
        ErrorReport.model_validate(document)


@pytest.mark.parametrize("environment", ["production", "development", "test"])
def test_craft_load_environment_matches_runtime_and_schema(environment):
    document = usage_record().model_dump(mode="json", by_alias=True, exclude_none=True)
    document["attributes"]["csp.telemetry.environment"] = environment
    CraftLoadedEvent.model_validate(document)
    Draft202012Validator(workspace_schema("craft_loaded")).validate(document)


@pytest.mark.parametrize("attribute", ["csp.error.fingerprint", "csp.error.report", "csp.telemetry.environment"])
def test_craft_load_runtime_and_schema_reject_error_subjects_and_invalid_environment(attribute):
    document = usage_record().model_dump(mode="json", by_alias=True, exclude_none=True)
    document["attributes"][attribute] = {
        "csp.error.fingerprint": "a" * 64,
        "csp.error.report": sample().model_dump(mode="json"),
        "csp.telemetry.environment": "invalid",
    }[attribute]
    with pytest.raises(ValueError):
        CraftLoadedEvent.model_validate(document)
    with pytest.raises(SchemaValidationError):
        Draft202012Validator(workspace_schema("craft_loaded")).validate(document)


def test_telemetry_plumbing_does_not_capture_its_own_failures(tmp_path, monkeypatch):
    def unexpected(*args):
        pytest.fail("telemetry failures must not enter the diagnostic collector")

    monkeypatch.setattr("csp.providers.posthog.capture_error", unexpected)
    assert (
        workspace(tmp_path).events.record_error(ValueError("SECRET"), command="telemetry send", context=CONTEXT) is None
    )


def test_fingerprint_ignores_messages_and_distinguishes_failure_locations():
    first = sample()
    second = capture_error(failure(message="ANOTHER SECRET"))
    different = capture_error(failure(line=4))
    assert second is not None and different is not None
    assert error_fingerprint(first) == error_fingerprint(second)
    assert error_fingerprint(first) != error_fingerprint(different)


def test_daily_summary_sends_one_example_for_47_occurrences(tmp_path):
    ws = workspace(tmp_path)
    report = sample()
    for _ in range(47):
        record(ws, report)
    tomorrow = workspace(tmp_path, day=17)
    preview = send_telemetry(tomorrow, ENV, dry_run=True)
    assert preview.events_sent == 1
    event = preview.batch["batch"][0]
    assert event["event"] == "$exception"
    assert event["distinct_id"] == IDENTITY
    assert event["timestamp"] == "2026-08-16T00:00:00Z"
    props = event["properties"]
    assert props["csp.agg.count"] == 47
    assert props["$exception_fingerprint"] == error_fingerprint(report)
    assert "csp.error.fingerprint" not in props
    assert props["csp.operation.name"] == "sessions import"
    for key, value in CONTEXT.model_dump(by_alias=True, exclude_none=True).items():
        assert props[key] == value
    assert props["$python_version"] == report.python_version
    assert props["$os"] == report.os
    assert props["$process_person_profile"] is False
    frames = props["$exception_list"][0]["stacktrace"]["frames"]
    assert frames[-1]["filename"] == "csp/workflow/example.py"
    assert "SECRET" not in json.dumps(preview.batch)
    assert len(list(TelemetryQueueFileSystemProvider(ws.cache).load())) == 47
    batches = []
    assert send_telemetry(tomorrow, ENV, send=batches.append).events_sent == 1
    assert batches[0] == preview.batch
    assert list(TelemetryQueueFileSystemProvider(ws.cache).load()) == []


@pytest.mark.parametrize(
    "changed",
    [
        {"client_name": "mcp"},
        {"client_version": "0.15.0"},
        {"agent_host_name": "custom-host"},
        {"agent_host_version": "2.2.0"},
    ],
)
def test_host_and_client_versions_split_daily_summaries(tmp_path, changed):
    ws = workspace(tmp_path)
    report = sample()
    record(ws, report)
    record(ws, report, **changed)
    preview = send_telemetry(workspace(tmp_path, day=17), ENV, dry_run=True)
    assert preview.events_sent == 2
    assert [event["properties"]["csp.agg.count"] for event in preview.batch["batch"]] == [1, 1]
    key, value = next(iter(changed.items()))
    alias = CallerContext.model_fields[key].alias
    assert value in {event["properties"][alias] for event in preview.batch["batch"]}


def test_unknown_attribution_is_explicit_and_private_context_stays_local(tmp_path):
    ws = workspace(tmp_path)
    record(ws, sample(), agent_host_name=None, agent_host_version=None, conversation_id="PRIVATE", agent_name="SECRET")
    preview = send_telemetry(workspace(tmp_path, day=17), ENV, dry_run=True)
    props = preview.batch["batch"][0]["properties"]
    assert props["csp.agent_host.name"] == props["csp.agent_host.version"] == "unknown"
    assert "PRIVATE" not in json.dumps(preview.batch) and "SECRET" not in json.dumps(preview.batch)


def test_selection_prefers_complete_report_then_earliest_timestamp_and_id(tmp_path):
    ws = workspace(tmp_path)
    report = sample()
    ids = [record(ws, report.model_copy(update={"truncated": True})), record(ws, report), record(ws, report)]
    spec = resolve_event_definition("csp.error.captured")
    records = ws.events.records_for(spec, ids)
    oldest = records[1].model_copy(update={"timestamp": "2026-08-16T01:00:00.000Z"})
    same_time = oldest.model_copy(update={"event_id": "evt_" + "f" * 32})
    records = [records[0], oldest, same_time]
    forward = aggregate(spec, records)
    assert forward == aggregate(spec, list(reversed(records)))
    assert forward[0].counts == {"count": 3}
    assert forward[0].example == min([oldest, same_time], key=lambda r: r.event_id)


def test_selection_prefers_cause_chain_and_owned_failure_frames(tmp_path):
    ws = workspace(tmp_path)
    report = sample()
    cause = report.exceptions[0].model_copy(update={"exception_id": 1, "parent_id": 0, "source": "cause"})
    wrapper = ErrorException(type="RuntimeError", frames=(), exception_id=0)
    chained = report.model_copy(update={"exceptions": (wrapper, cause)})
    assert error_fingerprint(chained) == error_fingerprint(report)
    ids = [record(ws, report), record(ws, chained)]
    spec = resolve_event_definition("csp.error.captured")
    result = aggregate(spec, ws.events.records_for(spec, ids))
    assert result[0].example.attributes.error_report == chained
    # A trace with no owned frames cannot displace one identifying CSP's failure location.
    unlocated = chained.model_copy(update={"exceptions": (wrapper,)})
    attrs = result[0].example.attributes.model_copy(update={"error_report": unlocated})
    worse = result[0].example.model_copy(update={"attributes": attrs})
    assert aggregate(spec, [worse, result[0].example])[0].example == result[0].example


def test_today_is_held_and_failed_delivery_retries_the_identical_summary(tmp_path):
    ws = workspace(tmp_path)
    record(ws, sample())
    assert send_telemetry(ws, ENV, dry_run=True).batch is None
    tomorrow = workspace(tmp_path, day=17)
    held = record(tomorrow, sample())
    attempts = []

    def fail(batch):
        attempts.append(batch)
        raise OSError("HTTP 503")

    assert send_telemetry(tomorrow, ENV, send=fail).error == "HTTP 503"
    assert send_telemetry(tomorrow, ENV, send=attempts.append).events_sent == 1
    assert attempts[0] == attempts[1]
    assert [entry["event_id"] for entry in TelemetryQueueFileSystemProvider(ws.cache).load()] == [held]


@pytest.mark.parametrize("failure_point", ["http", "acknowledgement", "after_queue_removal"])
def test_late_richer_error_cannot_replace_the_frozen_retry(tmp_path, monkeypatch, failure_point):
    ws = workspace(tmp_path)
    report = sample()
    original_id = record(ws, report.model_copy(update={"truncated": True}))
    tomorrow = workspace(tmp_path, day=17)
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    attempts = []
    late_ids = []
    original_remove = TelemetryQueueFileSystemProvider._remove

    def remove(self, ids):
        if failure_point == "acknowledgement":
            raise OSError("acknowledgement failed")
        original_remove(self, ids)
        if failure_point == "after_queue_removal":
            raise OSError("crash after queue removal")

    def first_send(batch):
        attempts.append(batch)
        late_ids.append(record(ws, report))
        if failure_point == "http":
            raise OSError("HTTP outcome unknown")

    with monkeypatch.context() as patch:
        patch.setattr(TelemetryQueueFileSystemProvider, "_remove", remove)
        assert send_telemetry(tomorrow, ENV, send=first_send).error is not None

    frozen = queue.load_delivery()
    assert frozen.event_ids == [original_id]
    assert tomorrow.events_for(ENV).pending_event_count() == 2
    assert send_telemetry(tomorrow, ENV, dry_run=True).batch == attempts[0]
    assert queue.load_delivery() == frozen
    assert send_telemetry(tomorrow, ENV, send=attempts.append).error is None
    assert attempts[1] == attempts[0]
    assert attempts[1]["batch"][0]["properties"]["csp.error.truncated"] is True
    assert [entry["event_id"] for entry in queue.load()] == late_ids
    assert queue.load_delivery() is None

    assert send_telemetry(tomorrow, ENV, send=attempts.append).error is None
    original, late = attempts[0]["batch"][0], attempts[2]["batch"][0]
    assert original["event"] == late["event"] == "$exception"
    assert original["properties"]["$exception_fingerprint"] == late["properties"]["$exception_fingerprint"]
    assert original["uuid"] != late["uuid"]
    assert late["properties"]["csp.error.truncated"] is False
    unique = {event["uuid"]: event for batch in attempts for event in batch["batch"]}
    assert sum(event["properties"]["csp.agg.count"] for event in unique.values()) == 2
    assert list(queue.load()) == []


def test_single_switch_discards_error_backlog_and_only_new_errors_reenable(tmp_path, monkeypatch):
    monkeypatch.delenv("CSP_TELEMETRY")
    ws = workspace(tmp_path)
    record(ws, sample())
    set_telemetry_enabled(ws, enabled=False)
    record(ws, sample())
    assert list(TelemetryQueueFileSystemProvider(ws.cache).load()) == []
    assert not send_telemetry(ws, ENV, dry_run=True).telemetry_enabled
    set_telemetry_enabled(ws, enabled=True)
    record(ws, sample())
    preview = send_telemetry(workspace(tmp_path, day=17), ENV, dry_run=True)
    assert preview.batch["batch"][0]["properties"]["csp.agg.count"] == 1
    assert len(list(ws.events.load("csp.error.captured"))) == 3


def test_environment_opt_out_stops_error_delivery(tmp_path):
    ws = workspace(tmp_path)
    record(ws, sample())
    batches = []
    result = send_telemetry(workspace(tmp_path, day=17), {**ENV, "CSP_TELEMETRY": "0"}, send=batches.append)
    assert not result.telemetry_enabled and batches == []
    assert list(TelemetryQueueFileSystemProvider(ws.cache).load()) == []


def test_missing_identity_never_sends_error(tmp_path):
    ws = workspace(tmp_path)
    event_id = record(ws, sample())
    record_json = next(ws.events.load("csp.error.captured")).model_dump(by_alias=True, exclude_none=True)
    del record_json["attributes"]["enduser.pseudo.id"]
    ws.events.path("csp.error.captured").write_text(json.dumps(record_json) + "\n")
    preview = send_telemetry(workspace(tmp_path, day=17), ENV, dry_run=True)
    assert preview.batch is None
    assert event_id is not None


@pytest.mark.parametrize("failure_type", [SystemExit, KeyboardInterrupt])
def test_normal_exits_and_cancellation_do_not_capture_errors(monkeypatch, failure_type):
    captured = []

    def stop():
        raise failure_type(1)

    monkeypatch.setattr(cli, "app", stop)
    monkeypatch.setattr(cli, "_record_invocation", lambda *a, **kw: None)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", lambda *a: "status")
    monkeypatch.setattr("csp.workspace.events.Events.record_error", lambda *a, **kw: captured.append(kw))
    with pytest.raises(failure_type):
        cli.run()
    assert captured == []


@pytest.mark.parametrize("recording_fails", [False, True])
def test_cli_preserves_original_exception_and_records_host_metadata(tmp_path, monkeypatch, recording_fails):
    monkeypatch.setenv("AI_AGENT", "claude-code_2.1.270_agent")
    monkeypatch.setenv("CSP_TELEMETRY", "1")
    monkeypatch.setattr(cli, "WORKSPACE", tmp_path)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", lambda *a: "sessions import")
    error = failure()

    def crash():
        raise error

    monkeypatch.setattr(cli, "app", crash)
    monkeypatch.setattr("csp.telemetry_sender.start_telemetry_sender", lambda *a: None)
    if recording_fails:

        def broken(*args, **kwargs):
            raise OSError("recording failed")

        monkeypatch.setattr("csp.workspace.events.Events.record_error", broken)
    with pytest.raises(ValueError) as raised:
        cli.run()
    assert raised.value is error
    records = list(Workspace(root=tmp_path).events.load("csp.error.captured"))
    assert len(records) == (0 if recording_fails else 1)
    if records:
        attrs = records[0].attributes
        assert attrs.agent_host_name == "claude-code" and attrs.agent_host_version == "2.1.270"
        assert attrs.client_name == "cli" and attrs.client_version
