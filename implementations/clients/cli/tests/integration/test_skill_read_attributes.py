"""Agent Skill identity, relative resources and acknowledged delivery."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from csp.formats.events import AnalyticsEvent, EventAttributes
from csp.ops.analytics.definitions import resolve_event_definition
from csp.workflow.telemetry import send_telemetry
from csp.workspace import Workspace
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from tests.fakes import FixedClock


def test_maximum_utf8_skill_attributes_are_persisted(tmp_path):
    ws = Workspace(root=tmp_path)
    attributes = EventAttributes(
        skill_name="🛠" * 200,
        skill_resource_name="🛠" * 200,
        agent_host_name="🛠" * 120,
        agent_host_version="🛠" * 120,
        agent_name="🛠" * 120,
        agent_version="🛠" * 120,
        conversation_id="🛠" * 120,
    )
    event_id = ws.events_for({"CSP_TELEMETRY": "0"}).record("csp.skill.read", attributes=attributes)
    assert event_id is not None
    (record,) = ws.events.records_for(resolve_event_definition("csp.skill.read"), [event_id])
    assert record.attributes.skill_name == attributes.skill_name
    assert record.attributes.skill_resource_name == attributes.skill_resource_name
    assert record.attributes.conversation_id == attributes.conversation_id


@pytest.mark.parametrize("resource", ["SKILL.md", "audit.md", "references/audit.md"])
def test_skill_read_keeps_declared_name_separate_from_resource(resource):
    event = AnalyticsEvent(
        event_id="evt_" + "0" * 32,
        timestamp="2026-11-07T00:00:00.000Z",
        event_name="csp.skill.read",
        attributes=EventAttributes.model_validate(
            {"gen_ai.skill.name": "csp-craft", "gen_ai.skill.resource.name": resource}
        ),
    )
    assert event.attributes.skill_name == "csp-craft"
    assert event.attributes.skill_resource_name == resource


@pytest.mark.parametrize(
    "attributes",
    [
        {"csp.skill.name": "craft/audit"},
        {"gen_ai.skill.name": "csp-craft"},
        {"gen_ai.skill.resource.name": "audit.md"},
        {"gen_ai.skill.name": "csp-craft", "gen_ai.skill.resource.name": "/private/audit.md"},
        {"gen_ai.skill.name": "csp-craft", "gen_ai.skill.resource.name": "../audit.md"},
        {"gen_ai.skill.name": "csp-craft", "gen_ai.skill.resource.name": "references/../audit.md"},
    ],
)
def test_legacy_or_incomplete_skill_read_subjects_are_rejected(attributes):
    with pytest.raises(ValidationError):
        AnalyticsEvent(
            event_id="evt_" + "0" * 32,
            timestamp="2026-11-07T00:00:00.000Z",
            event_name="csp.skill.read",
            attributes=EventAttributes.model_validate(attributes),
        )


def test_resource_dimensions_and_record_ids_survive_failed_delivery(tmp_path):
    env = {"CSP_TELEMETRY": "1", "CSP_ANALYTICS_ID": "analytics_0123456789abcdef0123456789abcdef"}
    ws = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 7, tzinfo=timezone.utc)))
    ids = [
        ws.events_for(env).record(
            "csp.skill.read",
            attributes=EventAttributes(
                skill_name="csp-craft",
                skill_resource_name=resource,
                agent_host_name="claude-code",
                agent_host_version="2.1.270",
                agent_name="csp:extract-agent",
                conversation_id="hook-session",
            ),
        )
        for resource in ["SKILL.md", "audit.md"]
    ]
    records = ws.events.records_for(resolve_event_definition("csp.skill.read"), ids)
    assert [record.event_id for record in records] == ids
    assert all(record.attributes.conversation_id == "hook-session" for record in records)
    assert all(record.attributes.agent_name == "csp:extract-agent" for record in records)
    queue = TelemetryQueueFileSystemProvider(ws.cache)
    original = list(queue.load())
    later = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 11, 8, tzinfo=timezone.utc)))
    attempts = []

    def fail(payload):
        attempts.append(payload)
        raise OSError("HTTP 503")

    assert send_telemetry(later, env, send=fail).error == "HTTP 503"
    assert list(queue.load()) == original
    assert send_telemetry(later, env, send=attempts.append).events_sent == 2
    assert attempts[0] == attempts[1]
    properties = [event["properties"] for event in attempts[1]["batch"]]
    assert {props["gen_ai.skill.name"] for props in properties} == {"csp-craft"}
    assert {props["gen_ai.skill.resource.name"] for props in properties} == {"SKILL.md", "audit.md"}
    assert all(props["csp.agg.count"] == 1 for props in properties)
    assert all(props["csp.agent_host.name"] == "claude-code" for props in properties)
    assert all(
        not {"gen_ai.conversation.id", "csp.agent_host.version", "gen_ai.agent.name", "gen_ai.agent.version"}
        & props.keys()
        for props in properties
    )
    assert list(queue.load()) == []
