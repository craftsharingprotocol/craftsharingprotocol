"""Stored occurrences produce the complete PostHog batch across retries."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csp.formats.events import AnalyticsEvent, EventAttributes
from csp.ops.analytics.definitions import all_event_definitions
from csp.workflow.telemetry import send_telemetry
from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from tests.fakes import FixedClock

FIXTURES = Path(__file__).parents[1] / "fixtures" / "telemetry"


def test_completed_day_http_batch_preserves_recorded_users_and_retry_payload(tmp_path, monkeypatch):
    documents = json.loads((FIXTURES / "occurrences.json").read_text())
    expected = json.loads((FIXTURES / "posthog_batch.json").read_text())
    ws = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 9, tzinfo=timezone.utc)))
    definitions = {definition.event_name: definition for definition in all_event_definitions()}
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    for document in documents:
        record = AnalyticsEvent.model_validate(document)
        definition = definitions[record.event_name]
        AnalyticsEventsFileSystemProvider(ws.analytics_dir, definition.event_name).append(record)
        queue.append(event_name=record.event_name, event_id=record.event_id, date=record.timestamp[:10])
    original = list(queue.load())
    attempts = []
    bodies = []

    class Response:
        def __enter__(self):
            self.status = 503 if len(attempts) == 1 else 200
            return self

        def __exit__(self, *args):
            return None

    def capture(request, timeout):
        assert request.full_url == "https://app.posthog.com/batch/"
        assert request.get_method() == "POST" and timeout == 5
        attempts.append(json.loads(request.data))
        bodies.append(request.data)
        return Response()

    monkeypatch.setattr("csp.providers.posthog.urlopen", capture)
    monkeypatch.setattr("csp.providers.posthog.POSTHOG_PROJECT_ID", "phc_test")
    sender_env = {
        "CSP_TELEMETRY": "1",
        "CSP_ANALYTICS_ID": "analytics_" + "c" * 32,
        "CSP_TELEMETRY_ENVIRONMENT": "development",
    }
    preview = send_telemetry(ws, sender_env, dry_run=True)
    assert preview.batch == expected
    assert list(queue.load()) == original and attempts == []
    assert send_telemetry(ws, sender_env).error == "Telemetry endpoint returned HTTP 503"
    assert list(queue.load()) == original
    assert queue.load_delivery().batch == expected
    report = send_telemetry(
        ws,
        {**sender_env, "CSP_ANALYTICS_ID": "analytics_" + "d" * 32, "CSP_TELEMETRY_ENVIRONMENT": "test"},
    )
    assert report.error is None and report.events_sent == 8
    assert attempts == [expected, expected]
    assert bodies[0] == bodies[1]
    assert queue.load_delivery() is None
    assert list(queue.load()) == [entry for entry in original if entry["date"] == "2026-11-09"]
    for definition in definitions.values():
        ids = [document["event_id"] for document in documents if document["event_name"] == definition.event_name]
        assert len(ws.events.records_for(definition, ids)) == len(ids)


@pytest.mark.parametrize("environment", [None, "production", "development", "test"])
def test_environment_is_recorded_and_not_replaced_by_sender(tmp_path, environment):
    ws = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 8, tzinfo=timezone.utc)))
    env = {"CSP_TELEMETRY": "1"}
    if environment is not None:
        env["CSP_TELEMETRY_ENVIRONMENT"] = environment
    assert ws.events_for(env).record(
        "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
    )
    recorded = list(ws.events.load("csp.operation.completed"))
    assert recorded[0].attributes.telemetry_environment == environment
    tomorrow = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 9, tzinfo=timezone.utc)))
    preview = send_telemetry(tomorrow, {**env, "CSP_TELEMETRY_ENVIRONMENT": "test"}, dry_run=True)
    assert preview.error is None and preview.events_sent == 1
    properties = preview.batch["batch"][0]["properties"]
    if environment in {None, "production"}:
        assert "csp.telemetry.environment" not in properties
    else:
        assert properties["csp.telemetry.environment"] == environment


def test_explicit_environment_overrides_environment_variable(tmp_path):
    ws = Workspace(root=tmp_path)
    assert ws.events_for({"CSP_TELEMETRY_ENVIRONMENT": "test"}).record(
        "csp.operation.completed",
        attributes=EventAttributes(operation_name="status", operation_success=True, telemetry_environment="production"),
    )
    assert next(ws.events.load("csp.operation.completed")).attributes.telemetry_environment == "production"


def test_invalid_environment_does_not_become_production_traffic(tmp_path):
    ws = Workspace(root=tmp_path)
    assert (
        ws.events_for({"CSP_TELEMETRY": "1", "CSP_TELEMETRY_ENVIRONMENT": "typo"}).record(
            "csp.operation.completed", attributes=EventAttributes(operation_name="status", operation_success=True)
        )
        is None
    )
    assert list(ws.events.load("csp.operation.completed")) == []
    assert ws.events.pending_event_count() == 0
