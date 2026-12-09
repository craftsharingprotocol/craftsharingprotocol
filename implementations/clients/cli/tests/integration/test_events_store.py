"""Canonical collection, durable history, and telemetry eligibility."""

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csp.formats.events import EventAttributes
from csp.ops.analytics.definitions import (
    EVENT_ID_RE,
    CountTally,
    SuccessFailureTally,
    all_event_definitions,
    new_event_id,
    resolve_event_definition,
)
from csp.workflow.telemetry import send_telemetry
from csp.workspace import Workspace
from csp.workspace.analytics_identity import resolve_analytics_id
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from tests.analytics_helpers import CRAFT_ID, URI
from tests.config_helpers import write_config
from tests.fakes import FixedClock


def workspace(root: Path) -> Workspace:
    root.mkdir(parents=True, exist_ok=True)
    write_config(root, "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n")
    return Workspace(root=root, clock=FixedClock(datetime(2026, 8, 16, tzinfo=timezone.utc)))


def test_unknown_event_names_list_the_supported_events():
    with pytest.raises(ValueError) as exc:
        resolve_event_definition("unknown.event")
    for definition in all_event_definitions():
        assert definition.event_name in str(exc.value)


def test_event_ids_are_well_formed_and_unique():
    ids = {new_event_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(EVENT_ID_RE.fullmatch(value) for value in ids)


def test_tallies_count_operation_outcomes_and_occurrences():
    outcomes = SuccessFailureTally()
    bucket = outcomes.seed()
    outcomes.add(bucket, {"csp.operation.success": True})
    outcomes.add(bucket, {"csp.operation.success": False})
    assert outcomes.properties(bucket) == {"success_count": 1, "failure_count": 1}
    occurrences = CountTally()
    bucket = occurrences.seed()
    occurrences.add(bucket, {})
    assert occurrences.properties(bucket) == {"count": 1}


@pytest.mark.parametrize("enabled", [True, False])
def test_every_event_is_retained_but_only_enabled_events_are_queued(tmp_path, enabled):
    ws = workspace(tmp_path)
    events = ws.events_for({"CSP_TELEMETRY": "1" if enabled else "0"})
    subjects = {
        "csp.craft.loaded": EventAttributes(craft_uri=URI, craft_id=CRAFT_ID),
        "csp.skill.read": EventAttributes(skill_name="csp-craft", skill_resource_name="SKILL.md"),
        "csp.operation.completed": EventAttributes(operation_name="status", operation_success=True),
    }
    ids = {}
    for event_name, attributes in subjects.items():
        ids[event_name] = events.record(event_name, attributes=attributes)
        (record,) = events.load(event_name)
        assert record.event_id == ids[event_name]
        assert record.attributes.analytics_id == resolve_analytics_id(ws.analytics_dir, {})
    queue = list(TelemetryQueueFileSystemProvider(ws.cache).load())
    assert {entry["event_id"] for entry in queue} == (set(ids.values()) if enabled else set())
    assert {entry["event_name"] for entry in queue} == (set(subjects) if enabled else set())
    shutil.rmtree(ws.cache)
    for event_name in subjects:
        (record,) = ws.events.load(event_name)
        assert record.event_id == ids[event_name]
        assert record.attributes.analytics_id == resolve_analytics_id(ws.analytics_dir, {})


def test_disabled_delivery_discards_eligibility_and_retains_history(tmp_path):
    ws = workspace(tmp_path)
    event_id = ws.events_for({"CSP_TELEMETRY": "1"}).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    report = send_telemetry(ws, {"CSP_TELEMETRY": "0"}, send=lambda _: pytest.fail("disabled telemetry sent"))
    assert not report.telemetry_enabled
    assert list(TelemetryQueueFileSystemProvider(ws.cache).load()) == []
    assert [record.event_id for record in ws.events.load("csp.operation.completed")] == [event_id]


def test_a_full_queue_schedules_delivery(tmp_path, monkeypatch):
    starts = []
    monkeypatch.setattr("csp.workspace.providers.telemetry_queue_fs.MAX_QUEUE_BYTES", 1)
    monkeypatch.setattr("csp.telemetry_sender.start_telemetry_sender", lambda *args: starts.append(args))
    ws = workspace(tmp_path)
    event_id = ws.events_for({"CSP_TELEMETRY": "1"}).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    assert starts and starts[0][0] == ws.root
    assert [record.event_id for record in ws.events.load("csp.operation.completed")] == [event_id]


def test_queue_storage_failure_preserves_the_local_event(tmp_path):
    ws = workspace(tmp_path)
    ws.cache.write_text("blocked")
    event_id = ws.events_for({"CSP_TELEMETRY": "1"}).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    assert event_id is not None
    assert [record.event_id for record in ws.events.load("csp.operation.completed")] == [event_id]


def test_queue_entries_with_the_wrong_shape_are_skipped(tmp_path):
    queue = TelemetryQueueFileSystemProvider(tmp_path)
    queue.path.parent.mkdir(parents=True)
    queue.path.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"event_name": "csp.operation.completed", "event_id": "evt_a", "date": "2026-08-16"},
                {"event_name": "csp.operation.completed", "event_id": 7, "date": "2026-08-16"},
                {"event_name": "csp.operation.completed"},
            ]
        )
        + "\n"
    )
    assert [entry["event_id"] for entry in queue.load()] == ["evt_a"]


def test_queue_acknowledgement_preserves_later_appends(tmp_path):
    queue = TelemetryQueueFileSystemProvider(tmp_path)
    queue.append(event_name="csp.operation.completed", event_id="evt_a", date="2026-08-16")
    snapshot = [entry["event_id"] for entry in queue.load()]
    queue.append(event_name="csp.operation.completed", event_id="evt_b", date="2026-08-17")
    queue.acknowledge_delivery(snapshot)
    assert [entry["event_id"] for entry in queue.load()] == ["evt_b"]


def test_an_unpersisted_identity_does_not_create_remote_users(tmp_path, monkeypatch):
    from csp.workspace.providers.stable_id_fs import StableIdFileSystemProvider

    def fail(*args):
        raise OSError("identity storage unavailable")

    monkeypatch.setattr(StableIdFileSystemProvider, "_write_temp", fail)
    ws = workspace(tmp_path)
    event_id = ws.events_for({"CSP_TELEMETRY": "1"}).record(
        "csp.craft.loaded", attributes=EventAttributes(craft_uri=URI, craft_id=CRAFT_ID)
    )
    assert event_id is not None
    (record,) = ws.events.load("csp.craft.loaded")
    assert record.attributes.analytics_id is None
    assert ws.usage.stats()[0].loads == 1
    today = Workspace(root=ws.root, clock=FixedClock(datetime(2026, 8, 17, tzinfo=timezone.utc)))
    report = send_telemetry(today, {"CSP_TELEMETRY": "1"}, send=lambda _: pytest.fail("unidentified event sent"))
    assert report.error is None and report.events_sent == 0
    assert [record.event_id for record in ws.events.load("csp.craft.loaded")] == [event_id]
