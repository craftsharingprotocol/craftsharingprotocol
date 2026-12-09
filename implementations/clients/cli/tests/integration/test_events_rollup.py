"""Daily telemetry consumes canonical events without exporting local context."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csp.formats.events import AnalyticsEvent, EventAttributes
from csp.ops.analytics.aggregation import DailyAggregate, aggregate
from csp.ops.analytics.definitions import new_event_id, resolve_event_definition
from csp.providers.posthog import build_posthog_event
from csp.workflow.telemetry import send_telemetry
from csp.workspace import Workspace
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from tests.analytics_helpers import usage_record
from tests.config_helpers import write_config
from tests.fakes import FixedClock

IDENTITY = "analytics_0123456789abcdef0123456789abcdef"
ENV = {"CSP_TELEMETRY": "1", "CSP_ANALYTICS_ID": IDENTITY}


def operation(*, client: str | None = "cli", success: bool = True, day: str = "2026-08-16") -> AnalyticsEvent:
    return AnalyticsEvent(
        event_id=new_event_id(),
        timestamp=f"{day}T12:00:00.000Z",
        event_name="csp.operation.completed",
        attributes=EventAttributes(
            client_name=client, operation_name="status", operation_success=success, analytics_id=IDENTITY
        ),
    )


def workspace(root: Path, day: int = 17) -> Workspace:
    root.mkdir(parents=True, exist_ok=True)
    write_config(root, "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n")
    return Workspace(root=root, clock=FixedClock(datetime(2026, 8, day, tzinfo=timezone.utc)))


def event(
    *,
    day: str = "2026-08-16",
    key: tuple[str, ...] = ("status", "cli", "unknown", "production"),
    success: int = 2,
    event_ids: tuple[str, ...] = ("evt_" + "a" * 32,),
) -> dict:
    return build_posthog_event(
        event_name="csp.operation.completed",
        analytics_id=IDENTITY,
        date=day,
        dimensions=resolve_event_definition("csp.operation.completed").dimension_properties(key),
        counts={"success_count": success, "failure_count": 1},
        event_ids=event_ids,
    )


def test_aggregation_preserves_clients_outcomes_and_days() -> None:
    records = [
        operation(),
        operation(success=False),
        operation(client="mcp"),
        operation(client=None),
        operation(day="2026-08-15"),
    ]
    result = aggregate(resolve_event_definition("csp.operation.completed"), records)
    assert result == [
        DailyAggregate(
            "2026-08-15",
            IDENTITY,
            ("status", "cli", "unknown", "production"),
            {"success": 1, "failure": 0},
            (records[4].event_id,),
        ),
        DailyAggregate(
            "2026-08-16",
            IDENTITY,
            ("status", "cli", "unknown", "production"),
            {"success": 1, "failure": 1},
            tuple(sorted(r.event_id for r in records[:2])),
        ),
        DailyAggregate(
            "2026-08-16",
            IDENTITY,
            ("status", "mcp", "unknown", "production"),
            {"success": 1, "failure": 0},
            (records[2].event_id,),
        ),
        DailyAggregate(
            "2026-08-16",
            IDENTITY,
            ("status", "unknown", "unknown", "production"),
            {"success": 1, "failure": 0},
            (records[3].event_id,),
        ),
    ]


def test_aggregate_delivery_identity_is_stable() -> None:
    assert event() == event()
    assert event()["timestamp"] == "2026-08-16T00:00:00Z"
    assert event()["uuid"] == event(success=3)["uuid"]
    assert event()["uuid"] != event(day="2026-08-15")["uuid"]
    assert event()["uuid"] != event(key=("status", "mcp", "unknown", "production"))["uuid"]
    assert event()["uuid"] != event(key=("status", "cli", "unknown", "test"))["uuid"]
    assert event()["uuid"] != event(event_ids=("evt_" + "b" * 32,))["uuid"]
    ids = ("evt_" + "a" * 32, "evt_" + "b" * 32)
    assert event(event_ids=ids) == event(event_ids=tuple(reversed(ids)))


def test_aggregate_order_is_reproducible() -> None:
    spec = resolve_event_definition("csp.operation.completed")
    records = [operation(day="2026-08-16"), operation(day="2026-08-15")]
    first = aggregate(spec, records)
    second = aggregate(spec, list(reversed(records)))
    assert first == second
    assert [row.date for row in first] == ["2026-08-15", "2026-08-16"]


def test_craft_telemetry_excludes_raw_locations_and_conversation_ids() -> None:
    record = usage_record(conversation_id="private-conversation")
    spec = resolve_event_definition("csp.craft.loaded")
    result = [
        build_posthog_event(
            event_name=spec.event_name,
            analytics_id=daily.analytics_id,
            date=daily.date,
            dimensions=spec.dimension_properties(daily.dimension_key),
            counts=spec.tally.properties(daily.counts),
            event_ids=daily.event_ids,
        )
        for daily in aggregate(spec, [record])
    ]
    assert result[0]["properties"]["csp.agg.count"] == 1
    encoded = json.dumps(result)
    assert "private-conversation" not in encoded
    assert record.attributes.craft_uri not in encoded
    assert "csp.craft.id" in result[0]["properties"]


def test_send_holds_back_today_and_drains_only_completed_days(tmp_path: Path) -> None:
    yesterday = workspace(tmp_path, day=16)
    events = yesterday.events_for(ENV)
    sent_id = events.record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    today = workspace(tmp_path)
    held_id = today.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    batches = []
    report = send_telemetry(today, ENV, send=batches.append)
    assert report.events_sent == 1
    assert batches[0]["batch"][0]["properties"]["csp.agg.success_count"] == 1
    assert [entry["event_id"] for entry in TelemetryQueueFileSystemProvider(today.cache).load()] == [held_id]
    assert sent_id != held_id


def test_dry_run_keeps_the_queue_and_does_not_send(tmp_path: Path) -> None:
    ws = workspace(tmp_path, day=16)
    ws.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    today = workspace(tmp_path)
    queue = TelemetryQueueFileSystemProvider(today.cache)
    before = list(queue.load())
    batches = []
    report = send_telemetry(today, ENV, send=batches.append, dry_run=True)
    assert report.events_sent == 1 and report.dry_run
    assert list(queue.load()) == before and batches == []


def test_preview_reports_when_an_active_sender_prevents_inspection(tmp_path):
    ws = workspace(tmp_path)
    with ws.events.send_lock() as acquired:
        assert acquired
        report = send_telemetry(ws, ENV, dry_run=True)
    assert report.error == "Telemetry delivery is in progress; retry preview."


def test_environment_opt_out_discards_backlog_without_removing_local_history(tmp_path):
    ws = workspace(tmp_path, day=16)
    attributes = EventAttributes(operation_name="status", operation_success=True)
    before = ws.events_for(ENV).record("csp.operation.completed", attributes=attributes)
    during = ws.events_for({**ENV, "CSP_TELEMETRY": "0"}).record("csp.operation.completed", attributes=attributes)
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    assert list(queue.load()) == []
    after = ws.events_for(ENV).record("csp.operation.completed", attributes=attributes)
    batches = []
    assert send_telemetry(workspace(tmp_path), ENV, send=batches.append).events_sent == 1
    assert batches[0]["batch"][0]["properties"]["csp.agg.success_count"] == 1
    assert {
        record.event_id
        for record in ws.events.records_for(
            resolve_event_definition("csp.operation.completed"), [before, during, after]
        )
    } == {before, during, after}


def test_missing_source_records_do_not_wedge_the_queue(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    queue.append(event_name="csp.operation.completed", event_id=new_event_id(), date="2026-08-16")
    assert send_telemetry(ws, ENV, send=lambda _: None).events_sent == 0
    assert list(queue.load()) == []


@pytest.mark.parametrize("enabled", [True, False])
def test_empty_workspace_sends_nothing(tmp_path: Path, enabled: bool) -> None:
    ws = workspace(tmp_path)
    batches = []
    report = send_telemetry(ws, {**ENV, "CSP_TELEMETRY": "1" if enabled else "0"}, send=batches.append)
    assert report.events_sent == 0 and batches == []


def test_storage_faults_do_not_escape_the_send_command(tmp_path: Path) -> None:
    (tmp_path / "blocked").write_text("file")
    ws = Workspace(root=tmp_path / "blocked" / "workspace")
    assert send_telemetry(ws, ENV).events_sent == 0


def test_delivery_failure_preserves_queue_and_retry_identity(tmp_path: Path) -> None:
    ws = workspace(tmp_path, day=16)
    ws.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    today = workspace(tmp_path)
    queue = TelemetryQueueFileSystemProvider(today.cache)
    before = list(queue.load())
    attempts = []

    def fail(payload):
        attempts.append(payload)
        assert list(queue.load()) == before
        raise OSError("delivery failed")

    failed = send_telemetry(today, ENV, send=fail)
    assert failed.error == "delivery failed"
    assert failed.events_sent == 0
    assert list(queue.load()) == before
    confirmed = send_telemetry(today, ENV, send=attempts.append)
    assert confirmed.events_sent == 1 and confirmed.error is None
    assert attempts[0] == attempts[1]
    assert list(queue.load()) == []


@pytest.mark.parametrize("failure_point", ["http", "acknowledgement", "after_queue_removal"])
def test_late_occurrences_survive_failed_delivery_and_retry(tmp_path, monkeypatch, failure_point):
    yesterday = workspace(tmp_path, day=16)
    attributes = EventAttributes(operation_name="status", operation_success=True)
    original_id = yesterday.events_for(ENV).record("csp.operation.completed", attributes=attributes)
    today = workspace(tmp_path)
    queue = TelemetryQueueFileSystemProvider(today.cache)
    attempts = []
    late_ids = []
    original_remove = TelemetryQueueFileSystemProvider._remove

    def remove(self, ids):
        if failure_point == "acknowledgement":
            raise OSError("acknowledgement failed")
        original_remove(self, ids)
        if failure_point == "after_queue_removal":
            raise OSError("crash after queue removal")

    def first_send(payload):
        attempts.append(payload)
        late_ids.append(yesterday.events_for(ENV).record("csp.operation.completed", attributes=attributes))
        if failure_point == "http":
            raise OSError("HTTP outcome unknown")

    with monkeypatch.context() as patch:
        patch.setattr(TelemetryQueueFileSystemProvider, "_remove", remove)
        assert send_telemetry(today, ENV, send=first_send).error is not None

    frozen = queue.load_delivery()
    assert frozen is not None and frozen.event_ids == [original_id]
    assert today.events_for(ENV).pending_event_count() == 2
    assert send_telemetry(today, ENV, dry_run=True).batch == attempts[0]
    assert queue.load_delivery() == frozen
    assert send_telemetry(today, ENV, send=attempts.append).error is None
    assert attempts[1] == attempts[0]
    assert [entry["event_id"] for entry in queue.load()] == late_ids
    assert queue.load_delivery() is None

    assert send_telemetry(today, ENV, send=attempts.append).error is None
    first, late = attempts[0]["batch"][0], attempts[2]["batch"][0]
    assert first["event"] == late["event"] and first["properties"] == late["properties"]
    assert first["uuid"] != late["uuid"]
    unique = {event["uuid"]: event for payload in attempts for event in payload["batch"]}
    assert sum(event["properties"]["csp.agg.success_count"] for event in unique.values()) == 2
    assert list(queue.load()) == []


def test_delivery_snapshot_failure_prevents_sending(tmp_path, monkeypatch):
    yesterday = workspace(tmp_path, day=16)
    event_id = yesterday.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )

    def fail(self, delivery):
        raise OSError("disk full")

    monkeypatch.setattr(TelemetryQueueFileSystemProvider, "save_delivery", fail)
    attempts = []
    report = send_telemetry(workspace(tmp_path), ENV, send=attempts.append)
    assert report.error == "disk full" and attempts == []
    assert [entry["event_id"] for entry in TelemetryQueueFileSystemProvider(yesterday.cache).load()] == [event_id]


def test_corrupt_delivery_snapshot_fails_without_sending_or_discarding(tmp_path):
    ws = workspace(tmp_path)
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    queue.path.parent.mkdir(parents=True)
    path = queue.path.with_name("pending_delivery.json")
    original = '{"event_ids": [], "batch": {}}'
    path.write_text(original)
    attempts = []
    report = send_telemetry(ws, ENV, send=attempts.append)
    assert report.error is not None and "Invalid pending telemetry batch" in report.error
    assert attempts == [] and path.read_text() == original


def test_disable_discards_failed_delivery_and_reenable_admits_only_new_events(tmp_path):
    from csp.workflow.config import set_telemetry_enabled

    yesterday = workspace(tmp_path, day=16)
    attributes = EventAttributes(operation_name="status", operation_success=True)
    yesterday.events_for(ENV).record("csp.operation.completed", attributes=attributes)
    today = workspace(tmp_path)
    attempts = []

    def fail(payload):
        attempts.append(payload)
        raise OSError("offline")

    assert send_telemetry(today, ENV, send=fail).error == "offline"
    queue = TelemetryQueueFileSystemProvider(today.cache)
    assert queue.load_delivery() is not None
    assert not send_telemetry(today, {"CSP_TELEMETRY": "0"}, dry_run=True).telemetry_enabled
    assert queue.load_delivery() is not None
    set_telemetry_enabled(today, enabled=False)
    assert queue.load_delivery() is None and list(queue.load()) == []
    set_telemetry_enabled(today, enabled=True)
    yesterday.events_for(ENV).record("csp.operation.completed", attributes=attributes)
    assert send_telemetry(today, ENV, send=attempts.append).events_sent == 1
    assert attempts[1]["batch"][0]["properties"]["csp.agg.success_count"] == 1
    assert attempts[0]["batch"][0]["uuid"] != attempts[1]["batch"][0]["uuid"]
    assert len(list(yesterday.events.load("csp.operation.completed"))) == 2


def test_disabled_dry_run_preserves_existing_pending_events(tmp_path: Path) -> None:
    ws = workspace(tmp_path, day=16)
    ws.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    before = list(queue.load())
    report = send_telemetry(ws, {**ENV, "CSP_TELEMETRY": "0"}, dry_run=True)
    assert not report.telemetry_enabled and report.dry_run
    assert list(queue.load()) == before


@pytest.mark.parametrize(
    "unreadable",
    [
        {"schema_version": 1, "kind": "csp.skill.read", "at": "2026-08-16T12:00:00", "props": {"topic": "craft/audit"}},
        {
            "schema_version": 4,
            "timestamp": "2026-08-16T12:00:00.000Z",
            "event_name": "csp.skill.read",
            "attributes": {},
        },
        {
            "schema_version": 4,
            "timestamp": "2026-08-16T12:00:00.000Z",
            "event_name": "csp.craft.loaded",
            "attributes": {"csp.craft.uri": "broken", "csp.craft.id": "craft_4z3gq4mysx9j79mr9dby5grfgq"},
        },
    ],
)
def test_unreadable_records_do_not_block_valid_daily_delivery(tmp_path: Path, unreadable: dict) -> None:
    from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider

    yesterday = workspace(tmp_path, day=16)
    yesterday.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    yesterday.events_for(ENV).record(
        "csp.skill.read", attributes=EventAttributes(skill_name="csp-craft", skill_resource_name="audit.md")
    )
    unreadable_id = new_event_id()
    stream_name = unreadable.get("event_name", "csp.skill.read")
    path = yesterday.events.path(stream_name)
    with path.open("a") as stream:
        stream.write(json.dumps({**unreadable, "event_id": unreadable_id}) + "\n")
    queue = TelemetryQueueFileSystemProvider(yesterday.cache)
    queue.append(event_name=stream_name, event_id=unreadable_id, date="2026-08-16")
    queue.append(event_name="cli_command", event_id=new_event_id(), date="2026-08-16")
    today = workspace(tmp_path)
    held_id = today.events_for(ENV).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    before = list(queue.load())
    attempts = []

    def fail(payload):
        attempts.append(payload)
        raise OSError("HTTP 503")

    assert send_telemetry(today, ENV, send=fail).error == "HTTP 503"
    assert list(queue.load()) == before
    report = send_telemetry(today, ENV, send=attempts.append)
    assert report.error is None and report.events_sent == 2
    assert attempts[0] == attempts[1]
    assert {event["event"] for event in attempts[1]["batch"]} == {"csp.operation.completed", "csp.skill.read"}
    assert [entry["event_id"] for entry in queue.load()] == [held_id]
    assert len(list(AnalyticsEventsFileSystemProvider(today.analytics_dir, "csp.skill.read").load())) == 1
    assert len(path.read_text().splitlines()) == (2 if stream_name == "csp.skill.read" else 1)


def test_disable_waits_for_delivery_then_clears_remaining_queue(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    from csp.workflow.config import set_telemetry_enabled
    from csp.workspace.events import Events

    yesterday = workspace(tmp_path, day=16)
    attributes = EventAttributes(operation_name="status", operation_success=True)
    sent_id = yesterday.events_for({}).record("csp.operation.completed", attributes=attributes)
    today = workspace(tmp_path)
    held_id = today.events_for({}).record("csp.operation.completed", attributes=attributes)
    delivering, release, disabling = Event(), Event(), Event()
    original_lock = Events.send_lock

    @contextmanager
    def observed_lock(self, *, blocking=False):
        if blocking:
            disabling.set()
        with original_lock(self, blocking=blocking) as acquired:
            yield acquired

    def deliver(payload):
        delivering.set()
        assert release.wait(5), "test did not release the simulated HTTP delivery"

    monkeypatch.setattr(Events, "send_lock", observed_lock)
    with ThreadPoolExecutor(max_workers=2) as executor:
        sender = executor.submit(send_telemetry, today, {}, send=deliver)
        try:
            assert delivering.wait(5), "sender did not reach HTTP delivery"
            transition = executor.submit(set_telemetry_enabled, today, enabled=False)
            assert disabling.wait(5), "disable did not request the delivery lock"
            assert today.events_for({}).telemetry_enabled()
            assert not transition.done()
        finally:
            release.set()
        assert sender.result(timeout=5).events_sent == 1
        transition.result(timeout=5)
    assert not today.events_for({}).telemetry_enabled()
    assert list(TelemetryQueueFileSystemProvider(today.cache).load()) == []
    assert len(today.events.records_for(resolve_event_definition("csp.operation.completed"), [sent_id, held_id])) == 2


def test_disable_clears_an_event_queued_by_a_concurrent_recorder(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    from csp.workflow.config import set_telemetry_enabled
    from csp.workspace.events import Events

    ws = workspace(tmp_path)
    appending, release, disabling = Event(), Event(), Event()
    original_append = TelemetryQueueFileSystemProvider.append
    original_lock = Events.send_lock

    def append(self, **kwargs):
        appending.set()
        assert release.wait(5), "test did not release the recorder"
        return original_append(self, **kwargs)

    @contextmanager
    def observed_lock(self, *, blocking=False):
        with original_lock(self, blocking=blocking) as acquired:
            if blocking:
                disabling.set()
            yield acquired

    monkeypatch.setattr(TelemetryQueueFileSystemProvider, "append", append)
    monkeypatch.setattr(Events, "send_lock", observed_lock)
    with ThreadPoolExecutor(max_workers=2) as executor:
        recorded = executor.submit(
            ws.events_for({}).record,
            "csp.operation.completed",
            attributes=EventAttributes(operation_name="status", operation_success=True),
        )
        try:
            assert appending.wait(5), "recorder did not reach queue append"
            transition = executor.submit(set_telemetry_enabled, ws, enabled=False)
            assert disabling.wait(5), "disable did not acquire the delivery lock"
            assert not transition.done()
        finally:
            release.set()
        event_id = recorded.result(timeout=5)
        transition.result(timeout=5)
    assert list(TelemetryQueueFileSystemProvider(ws.cache).load()) == []
    assert not ws.events_for({}).telemetry_enabled()
    assert len(ws.events.records_for(resolve_event_definition("csp.operation.completed"), [event_id])) == 1
